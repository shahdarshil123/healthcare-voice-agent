"""The tools the chat agent (app/agent.py) may use, and how to run them.

A "tool" is a function the language model can ask us to run: it writes the tool's name and arguments, WE run the
function, and give the model the result to read. The model never runs anything itself.

Two kinds of tools, both calling the same code as the website and the MCP server (app/clinic_info.py,
app/appointments.py, app/proposals.py), so all three follow exactly the same rules:

- Look-up tools (Phase 6.2), for everyone: documents, doctors, departments, free times.
- PROPOSE tools (Phase 6.4), only for a signed-in patient: prepare a booking, a move, or a cancellation. They
  change NOTHING: they check it, and store it as the conversation's pending action (app/chat_actions.py). Only
  the user can confirm it, by pressing Confirm or saying "yes", and the server checks that, never the model.
  There is deliberately no tool that confirms. They're called by the agent's intent step (app/booking_intent.py)
  with details the model filled into a checked form, rather than offered to the model as tools.

Who is asking comes from the login (ToolContext), never from the model's arguments. A patient_id argument only
says "for which of my family", and is checked against the login (themselves, or a child they are guardian of).

The model's arguments are untrusted input: each tool validates them, and any problem comes back to the model as
{"status": "error", "message": ...} so it can correct itself, instead of crashing the chat.
"""

import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, validate_call
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import chat_actions
from app.appointments import AppointmentError, NotAuthorized, actor_for_user, cancellation_terms, find_next_available
from app.appointments import get_doctor_availability as availability_on_day
from app.availability_lookup import APPOINTMENTS_PHONE, TYPES_BY_DEPARTMENT, as_ranges, current_time
from app.clinic import CLINIC
from app.clinic_info import describe_appointment, describe_doctor, describe_proposal, in_hospital_time
from app.clinic_info import search_doctors as find_doctors
from app.database import session_factory
from app.doctors import get_doctor
from app.knowledge import KnowledgeError, search
from app.models import User
from app.proposals import propose_booking as propose_booking_service
from app.proposals import propose_reschedule as propose_reschedule_service

logger = logging.getLogger("carevoice.agent")

# Opened only when a tool needs it. Tests replace this with a session factory for the test database.
database = session_factory

MAX_EXCERPTS = 3
DoctorId = Annotated[str, Field(pattern=r"^dr-[a-z-]+$")]
AppointmentType = Annotated[str, Field(pattern=r"^[a-z_]+$", max_length=40)]
AppointmentId = Annotated[str, Field(pattern=r"^A-\d{4,}$")]
PatientId = Annotated[str, Field(pattern=r"^P-\d{4}$")]


@dataclass
class ToolContext:
    """Who is asking, and in which conversation: from the server (the login), never from the model."""

    user: User | None
    conversation_id: str
    facts: list[str] = field(default_factory=list)  # the patient's record and free times, for the intent step
    session: Session | None = None  # the request's database session: proposals are saved (committed) in it
    prepared: list[chat_actions.PendingAction] = field(default_factory=list)  # proposals made in this turn

    @property
    def is_patient(self) -> bool:
        return self.user is not None and self.user.role == "patient" and self.user.patient_id is not None


@validate_call
def search_documents(query: Annotated[str, Field(min_length=2, max_length=200)]) -> dict[str, Any]:
    excerpts = search(query, top_k=MAX_EXCERPTS)
    return {"excerpts": [{"title": e.title, "section": e.section, "text": e.text} for e in excerpts]}


@validate_call
def search_doctors(name: Annotated[str | None, Field(max_length=80)] = None,
                   department_id: Annotated[str | None, Field(max_length=60)] = None,
                   language: Annotated[str | None, Field(max_length=40)] = None) -> dict[str, Any]:
    doctors, name_match = find_doctors(name, department_id, language)
    return {"name_match": name_match,
            "doctors": [{**describe_doctor(d), "appointment_types": sorted(TYPES_BY_DEPARTMENT[d["department_id"]])}
                        for d in doctors]}


@validate_call
def list_departments() -> dict[str, Any]:
    return {"departments": [{"department_id": d["id"], "name": d["name"], "location": d["location"],
                             "phone": d["phone"]} for d in CLINIC["departments"]]}


@validate_call
def get_doctor_availability(doctor_id: DoctorId, appointment_type: AppointmentType,
                            day: date | None = None) -> dict[str, Any]:
    now = current_time()
    doctor = get_doctor(doctor_id)
    if doctor is None:
        return {"status": "error", "message": f"There is no doctor with the ID {doctor_id}. Use search_doctors."}
    if day is not None and day < now.date():
        return {"status": "error", "message": f"{day} is in the past. Today is {now:%A %Y-%m-%d}."}
    minutes = TYPES_BY_DEPARTMENT[doctor["department_id"]].get(appointment_type)
    with database() as session:
        if day is None:
            slots = find_next_available(session, doctor_id=doctor_id, appointment_type=appointment_type, now=now)
            free = ", ".join(f"{s:%A %d %B %Y} {s:%H:%M}" for s in slots) or "none in the next 14 days"
            return {"doctor_name": doctor["name"], "appointment_type": appointment_type,
                    "duration_minutes": minutes, "next_free_start_times": free}
        slots = availability_on_day(session, doctor_id=doctor_id, appointment_type=appointment_type,
                                    day=day, now=now).slots
    return {"doctor_name": doctor["name"], "appointment_type": appointment_type, "duration_minutes": minutes,
            "day": f"{day:%A %d %B %Y}", "free_start_times": as_ranges(slots) or "NO free times on this day"}


# ---------- Propose tools: signed-in patients only. They change nothing (see the top of this file) ----------

WITH_CONTEXT = validate_call(config={"arbitrary_types_allowed": True})
CONFIRM_HINT = ("Nothing has changed yet. The user now sees these details with a Confirm button. In one or two "
                "sentences, tell them what you prepared, and ask them to check it and press Confirm or say yes.")


def signed_in_patient(context: ToolContext | None) -> User:
    if context is None or not context.is_patient:
        raise NotAuthorized("Only a signed-in patient can do this. Ask them to sign in to the patient portal.")
    assert context.user is not None
    return context.user


@contextmanager
def saving_session(context: ToolContext) -> Iterator[Session]:
    """The request's own session (committed at the end), or a new one: where a proposal is saved."""
    if context.session is not None:
        yield context.session
        context.session.commit()
    else:
        with database() as session, session.begin():
            yield session


def prepared(context: ToolContext, action: chat_actions.PendingAction) -> dict[str, Any]:
    """Store the proposal as the conversation's pending action, and tell the model what to say."""
    assert context.user is not None
    chat_actions.save(context.user.id, context.conversation_id, action)
    context.prepared.append(action)
    return {"prepared": True, "changed_anything": False, "summary": action.summary, "next_step": CONFIRM_HINT}


@WITH_CONTEXT
def propose_booking(context: ToolContext | None, doctor_id: DoctorId, appointment_type: AppointmentType,
                    starts_at: datetime, mode: Literal["in_person", "telehealth"] = "in_person",
                    patient_id: PatientId | None = None) -> dict[str, Any]:
    # pylint: disable=too-many-arguments,too-many-positional-arguments  # the model sends them by name, as JSON
    actor, now = actor_for_user(signed_in_patient(context)), current_time()
    assert context is not None
    with saving_session(context) as session:  # saves the proposal (books nothing)
        proposal = propose_booking_service(session, actor, patient_id=patient_id or actor.patient_id,
                                           doctor_id=doctor_id, appointment_type=appointment_type,
                                           starts_at=in_hospital_time(starts_at), mode=mode, now=now)
    summary = "Book: " + describe_proposal(proposal)["summary"]
    return prepared(context, chat_actions.new_action("book", summary, now, proposal_id=proposal.proposal_id,
                                                     patient_id=proposal.patient_id))


@WITH_CONTEXT
def propose_reschedule(context: ToolContext | None, appointment_id: AppointmentId,
                       starts_at: datetime) -> dict[str, Any]:
    actor, now = actor_for_user(signed_in_patient(context)), current_time()
    assert context is not None
    with saving_session(context) as session:
        proposal = propose_reschedule_service(session, actor, appointment_id=appointment_id,
                                              starts_at=in_hospital_time(starts_at), now=now)
    summary = describe_proposal(proposal)["summary"]
    if not proposal.late_fee_usd:
        summary += " Moving it now is free, because it is more than 24 hours away."
    return prepared(context, chat_actions.new_action("reschedule", summary, now, proposal_id=proposal.proposal_id,
                                                     fee_usd=proposal.late_fee_usd, patient_id=proposal.patient_id))


@WITH_CONTEXT
def propose_cancellation(context: ToolContext | None, appointment_id: AppointmentId) -> dict[str, Any]:
    actor, now = actor_for_user(signed_in_patient(context)), current_time()
    assert context is not None
    with saving_session(context) as session:  # saves nothing: only checks it can be cancelled, and what it costs
        terms = cancellation_terms(session, actor, appointment_id, now)
        appointment = describe_appointment(terms.appointment)
    return prepared(context, chat_actions.new_action(
        "cancel", chat_actions.cancel_summary(appointment, terms.fee_usd), now, appointment_id=appointment_id,
        fee_usd=terms.fee_usd, patient_id=appointment["patient_id"]))


# What the model is told about each tool: its name, what it's for, and its arguments (as a JSON Schema).
TOOL_SPECS: list[dict] = [
    {"type": "function", "function": {
        "name": "search_documents",
        "description": "Search the hospital's documents (policies, fees, hours, parking, visiting, insurance). "
                       "Use it when the excerpts you were given don't answer the question.",
        "parameters": {"type": "object", "required": ["query"], "properties": {
            "query": {"type": "string", "description": "What to look for, e.g. 'parking fees'."}}}}},
    {"type": "function", "function": {
        "name": "search_doctors",
        "description": "Find doctors by name, department and/or spoken language. Returns each doctor's ID, "
                       "weekly schedule, and appointment types. name_match: resolved, ambiguous (ask which), "
                       "possible (confirm with the user), or not_found.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "A doctor's name, e.g. 'Dr. Chen'."},
            "department_id": {"type": "string", "description": "From list_departments, e.g. 'cardiology'."},
            "language": {"type": "string", "description": "A spoken language, e.g. 'Spanish'."}}}}},
    {"type": "function", "function": {
        "name": "list_departments",
        "description": "The hospital's departments, with their IDs, locations and phone numbers.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_doctor_availability",
        "description": "Free appointment start times with one doctor, for one appointment type. Nothing is "
                       "booked by asking. Leave out day for the next free times.",
        "parameters": {"type": "object", "required": ["doctor_id", "appointment_type"], "properties": {
            "doctor_id": {"type": "string", "description": "From search_doctors, e.g. 'dr-maya-chen'."},
            "appointment_type": {"type": "string",
                                 "description": "One of the doctor's appointment types, e.g. 'follow_up'."},
            "day": {"type": "string", "description": "A date as YYYY-MM-DD."}}}}},
]

FOR_WHOM = {"type": "string", "description": "Leave out for the signed-in user. Set it only for one of their "
                                            "children listed in <patient_context>, e.g. 'P-1004'."}
STARTS_AT = {"type": "string", "description": "A free start time from the availability lookup or "
                                              "get_doctor_availability, as YYYY-MM-DDTHH:MM, e.g. 2026-10-28T09:00."}
APPOINTMENT_ID = {"type": "string", "description": "From <patient_context>, e.g. 'A-1003'."}
PROPOSE_SPECS: list[dict] = [
    {"type": "function", "function": {
        "name": "propose_booking",
        "description": "Prepare a NEW appointment for the signed-in user (or their child) for them to confirm. "
                       "Books nothing: the user confirms it themselves.",
        "parameters": {"type": "object", "required": ["doctor_id", "appointment_type", "starts_at"], "properties": {
            "doctor_id": {"type": "string", "description": "From search_doctors, e.g. 'dr-maya-chen'."},
            "appointment_type": {"type": "string", "description": "One of the doctor's appointment types."},
            "starts_at": STARTS_AT,
            "mode": {"type": "string", "enum": ["in_person", "telehealth"]},
            "patient_id": FOR_WHOM}}}},
    {"type": "function", "function": {
        "name": "propose_reschedule",
        "description": "Prepare MOVING one of the user's booked appointments to a new time (same doctor and type), "
                       "for them to confirm. Changes nothing until they confirm.",
        "parameters": {"type": "object", "required": ["appointment_id", "starts_at"], "properties": {
            "appointment_id": APPOINTMENT_ID, "starts_at": STARTS_AT}}}},
    {"type": "function", "function": {
        "name": "propose_cancellation",
        "description": "Prepare CANCELLING one of the user's booked appointments, with its cost, for them to "
                       "confirm. Cancels nothing until they confirm.",
        "parameters": {"type": "object", "required": ["appointment_id"], "properties": {
            "appointment_id": APPOINTMENT_ID}}}},
]

PROPOSE_TOOLS: dict[str, Callable[..., dict[str, Any]]] = {
    "propose_booking": propose_booking,
    "propose_reschedule": propose_reschedule,
    "propose_cancellation": propose_cancellation,
}


def tool_specs_for(context: ToolContext | None) -> list[dict]:  # pylint: disable=unused-argument
    """The tools the model is offered: the look-up tools. (PROPOSE_SPECS describe the propose tools' arguments,
    but the model doesn't call them itself: measured, it often said "I've prepared it" without calling them.)"""
    return TOOL_SPECS


TOOLS: dict[str, Callable[..., dict[str, Any]]] = {
    "search_documents": search_documents,
    "search_doctors": search_doctors,
    "list_departments": list_departments,
    "get_doctor_availability": get_doctor_availability,
}


def loggable(arguments: dict) -> dict:
    """A tool's arguments for the log, with patient IDs masked."""
    return {key: ("P-****" if key == "patient_id" and value else value) for key, value in arguments.items()}


def run_tool(name: str, arguments: dict | None, context: ToolContext | None = None,
             by: str = "model") -> dict[str, Any]:
    """Run the tool the model asked for, and always return a result it can read (never raise).

    by: who asked for it, for the log: "model" (the AI chose it) or "intent" (the intent step, app/agent.py).
    """
    start = time.perf_counter()
    tool = TOOLS.get(name) or PROPOSE_TOOLS.get(name)
    arguments = dict(arguments or {})
    arguments.pop("context", None)  # only the server sets who is asking
    if tool is None:
        result = {"status": "error", "message": f"There is no tool named {name!r}."}
    else:
        try:
            if name in PROPOSE_TOOLS:
                result = {"status": "ok", **tool(context, **arguments)}
            else:
                result = {"status": "ok", **tool(**arguments)}  # a tool's own "status": "error" wins
        except ValidationError as error:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
            result = {"status": "error", "message": f"Invalid arguments: {problems}"}
        except AppointmentError as error:
            result = {"status": "error", "message": str(error)}
        except (SQLAlchemyError, KnowledgeError):
            logger.exception("tool %s failed", name)
            result = {"status": "error", "message": "That system is unavailable right now. Suggest calling the "
                                                    f"appointments line at {APPOINTMENTS_PHONE}."}
    logger.info(json.dumps({
        "event": "tool_call", "conversation_id": context.conversation_id if context else None, "by": by,
        "tool": name, "arguments": loggable(arguments), "status": result["status"],
        **({"error": result.get("message")} if result["status"] == "error" else {}),
        "seconds": round(time.perf_counter() - start, 3)}, default=str))
    return result
