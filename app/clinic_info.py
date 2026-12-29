"""How appointments, doctors, departments and times are described to the outside world: the website's API
(app/api/) and the AI's tools (app/mcp_server.py) both use these, so both say exactly the same thing.

Times are always shown in hospital time, with the offset (e.g. 2026-10-27T09:00-07:00) and in words.
"""

import re
from datetime import datetime
from typing import Any

from app.appointments import HOSPITAL_TIME_ZONE
from app.clinic import CLINIC
from app.doctors import DEPARTMENT_NAMES, get_doctor, resolve_name
from app.models import Appointment
from app.proposals import Proposal


def in_hospital_time(moment: datetime) -> datetime:
    """A time without a time zone ("2026-10-27T09:00") is read as hospital local time."""
    return moment.replace(tzinfo=HOSPITAL_TIME_ZONE) if moment.tzinfo is None else moment


def describe_time(moment: datetime) -> dict[str, str]:
    local = moment.astimezone(HOSPITAL_TIME_ZONE)
    return {"starts_at": local.isoformat(timespec="minutes"), "when": f"{local:%A %d %B %Y, %H:%M}"}


def describe_appointment(appointment: Appointment) -> dict[str, Any]:
    return {
        "appointment_id": appointment.id,
        "patient_id": appointment.patient_id,
        "doctor_id": appointment.doctor_id,
        "doctor_name": get_doctor(appointment.doctor_id)["name"],
        "department": DEPARTMENT_NAMES[appointment.department_id],
        "appointment_type": appointment.appointment_type,
        "duration_minutes": appointment.duration_minutes,
        **describe_time(appointment.starts_at),
        "mode": appointment.mode,
        "status": appointment.status,
    }


def describe_doctor(doctor: dict) -> dict[str, Any]:
    return {
        "doctor_id": doctor["id"],
        "name": doctor["name"],
        "department_id": doctor["department_id"],
        "department": DEPARTMENT_NAMES[doctor["department_id"]],
        "languages": doctor["languages"],
        "accepting_new_patients": doctor["accepting_new_patients"],
        "weekly_schedule": [f"{shift['day'].title()} {shift['start']}-{shift['end']}"
                            for shift in doctor["weekly_schedule"]],
    }


def describe_department(department: dict) -> dict[str, Any]:
    return {
        "department_id": department["id"],
        "name": department["name"],
        "location": department["location"],
        "phone": department["phone"],
        "telehealth_available": department["telehealth_available"],
        "appointment_types": department["appointment_types"],
    }


def search_doctors(name: str | None = None, department_id: str | None = None,
                   language: str | None = None) -> tuple[list[dict], str | None]:
    """Doctors matching all the given filters, and how sure the name match is (None if no name was given).

    name_match: "resolved" (one doctor), "ambiguous" (several share that name), "possible" (similar spelling or
    sound: confirm with the user), or "not_found".
    """
    doctors, name_match = CLINIC["doctors"], None
    if name:
        match = resolve_name(re.sub(r"^\s*(dr|doctor)\.?\s+", "", name, flags=re.IGNORECASE))
        doctors, name_match = match.candidates, match.status
    if department_id:
        doctors = [doctor for doctor in doctors if doctor["department_id"] == department_id]
    if language:
        doctors = [doctor for doctor in doctors
                   if language.casefold() in (spoken.casefold() for spoken in doctor["languages"])]
    return doctors, name_match


def describe_proposal(proposal: Proposal) -> dict[str, Any]:
    """A proposal, with a one-sentence summary to show (or read out) before the user confirms."""
    when = describe_time(proposal.starts_at)
    summary = (f"{proposal.appointment_type.replace('_', ' ')} ({proposal.duration_minutes} minutes, "
               f"{proposal.mode.replace('_', ' ')}) with {proposal.doctor_name}, {proposal.department_name}, "
               f"on {when['when']}, for patient {proposal.patient_id}.")
    if proposal.replaces_appointment_id:
        summary = f"Move appointment {proposal.replaces_appointment_id} to: {summary}"
        if proposal.late_fee_usd:
            summary += f" This is less than the notice period, so the late fee of ${proposal.late_fee_usd} applies."
    return {
        "proposal_id": proposal.proposal_id,
        "expires_at": describe_time(proposal.expires_at)["starts_at"],
        "summary": summary,
        "patient_id": proposal.patient_id,
        "doctor_id": proposal.doctor_id,
        "doctor_name": proposal.doctor_name,
        "department": proposal.department_name,
        "appointment_type": proposal.appointment_type,
        "duration_minutes": proposal.duration_minutes,
        "mode": proposal.mode,
        "replaces_appointment_id": proposal.replaces_appointment_id,
        "late_fee_usd": proposal.late_fee_usd,
        **when,
    }
