"""Two-step booking: propose an appointment, then confirm it.

1. propose_booking() checks every booking rule and that the slot is free right now, then remembers the exact
   details under a random proposal ID. NOTHING is booked. The assistant reads the summary back to the user.
2. confirm_booking() books exactly those remembered details, and only for the person who proposed them.

Why two steps: with a single create_appointment(..., confirmed=True), an LLM could "confirm" on the user's behalf
just by setting the flag. Here, booking needs a proposal ID that only exists after a summary was produced, and the
agent (Phase 6) only sends it after the user says yes. The details can't change between the two steps, because
the confirmation carries only the ID, not the details.

The proposal ID is also the idempotency key, so confirming twice (e.g. after a timeout) books once.
Proposals live in this process's memory for PROPOSAL_MINUTES, like conversations (app/conversations.py).
"""

import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.appointments import (
    HOSPITAL_TIME_ZONE,
    Actor,
    AppointmentError,
    SlotUnavailable,
    authorize,
    check_booking_rules,
    create_appointment,
    find_doctor_and_type,
    get_doctor_availability,
)
from app.models import Appointment

PROPOSAL_MINUTES = 10


class ProposalNotFound(AppointmentError):
    code = "proposal_not_found"


@dataclass(frozen=True)
class Proposal:  # pylint: disable=too-many-instance-attributes  # a record of every detail that will be booked
    """An appointment that passed every check but is NOT booked yet."""

    proposal_id: str
    proposed_by: str  # the actor's patient ID: only they can confirm it
    patient_id: str
    doctor_id: str
    doctor_name: str
    department_name: str
    appointment_type: str
    duration_minutes: int
    starts_at: datetime
    mode: str
    expires_at: datetime


_proposals: dict[str, Proposal] = {}
_lock = threading.Lock()  # the MCP server runs tools in worker threads


def propose_booking(session: Session, actor: Actor, *, patient_id: str, doctor_id: str, appointment_type: str,
                    starts_at: datetime, now: datetime, mode: str = "in_person") -> Proposal:
    # pylint: disable=too-many-locals  # each local is one checked detail of the proposal
    """Check a booking without making it. Raises the same AppointmentErrors create_appointment() would."""
    if starts_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("starts_at and now must include a time zone")
    authorize(session, actor, patient_id, now)
    doctor, department, kind = find_doctor_and_type(session, doctor_id, appointment_type)
    check_booking_rules(session, patient_id=patient_id, doctor=doctor, department=department, kind=kind,
                        starts_at=starts_at, mode=mode, now=now)

    # The slot checks the database makes at booking time, done early so the user isn't asked to confirm a
    # time that's already taken. They're repeated when the booking is confirmed.
    day = starts_at.astimezone(HOSPITAL_TIME_ZONE).date()
    free = get_doctor_availability(session, doctor_id=doctor.id, appointment_type=appointment_type, day=day,
                                   now=now).slots
    if starts_at not in free:
        raise SlotUnavailable(f"{doctor.name} already has an appointment at that time.")
    ends_at = starts_at + timedelta(minutes=kind.duration_minutes)
    clash = session.scalar(select(Appointment.id).where(
        Appointment.patient_id == patient_id, Appointment.status == "booked",
        Appointment.starts_at < ends_at, Appointment.ends_at > starts_at))
    if clash is not None:
        raise SlotUnavailable("You already have another appointment at that time.")

    proposal = Proposal(
        proposal_id=f"prop-{secrets.token_urlsafe(16)}", proposed_by=actor.patient_id, patient_id=patient_id,
        doctor_id=doctor.id, doctor_name=doctor.name, department_name=department.name,
        appointment_type=appointment_type, duration_minutes=kind.duration_minutes, starts_at=starts_at, mode=mode,
        expires_at=now + timedelta(minutes=PROPOSAL_MINUTES),
    )
    with _lock:
        for proposal_id in [key for key, old in _proposals.items() if now >= old.expires_at]:
            del _proposals[proposal_id]  # forget expired proposals
        _proposals[proposal.proposal_id] = proposal
    return proposal


def confirm_booking(session: Session, actor: Actor, proposal_id: str, now: datetime) -> Appointment:
    """Book exactly what was proposed. Every rule is checked again, since the slot may have gone meanwhile."""
    with _lock:
        proposal = _proposals.get(proposal_id)
    # Someone else's proposal is reported as not found, like someone else's appointment.
    if proposal is None or proposal.proposed_by != actor.patient_id or now >= proposal.expires_at:
        raise ProposalNotFound("That booking proposal doesn't exist or has expired. Please check the time again.")
    return create_appointment(session, actor, patient_id=proposal.patient_id, doctor_id=proposal.doctor_id,
                              appointment_type=proposal.appointment_type, starts_at=proposal.starts_at, now=now,
                              mode=proposal.mode, idempotency_key=proposal.proposal_id)
