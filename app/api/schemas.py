"""The shapes of API responses, shared by several routers.

Declaring them (instead of returning plain dicts) does three things: FastAPI checks every response matches,
/docs shows the exact shape of every response, and the React app (Part E) can generate TypeScript types from them.
"""

from datetime import date
from typing import Generic, TypeVar

from pydantic import BaseModel

from app.clinic_info import describe_appointment
from app.models import Appointment

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """One page of a long list. The frontend shows items, and uses total to draw the page buttons."""

    items: list[T]
    total: int
    limit: int
    offset: int


class TimeOut(BaseModel):
    starts_at: str  # hospital time with its offset, e.g. 2026-10-27T09:00-07:00
    when: str  # in words, e.g. "Tuesday 27 October 2026, 09:00"


class AppointmentTypeOut(BaseModel):
    type: str  # e.g. follow_up
    duration_minutes: int


class DepartmentOut(BaseModel):
    department_id: str
    name: str
    location: str
    phone: str
    telehealth_available: bool
    appointment_types: list[AppointmentTypeOut]


class DoctorOut(BaseModel):
    doctor_id: str
    name: str
    department_id: str
    department: str
    languages: list[str]
    accepting_new_patients: bool
    weekly_schedule: list[str]


class AppointmentOut(BaseModel):
    appointment_id: str
    patient_id: str
    doctor_id: str
    doctor_name: str
    department: str
    appointment_type: str
    duration_minutes: int
    starts_at: str
    when: str
    mode: str
    status: str
    cancellation_fee_usd: int | None = None
    rescheduled_from_id: str | None = None
    can_change: bool = False  # booked and still in the future: it may be cancelled or moved

    @classmethod
    def of(cls, appointment: Appointment, now=None) -> "AppointmentOut":
        can_change = appointment.status == "booked" and (now is None or appointment.starts_at > now)
        return cls(**describe_appointment(appointment), cancellation_fee_usd=appointment.cancellation_fee_usd,
                   rescheduled_from_id=appointment.rescheduled_from_id, can_change=can_change)


class ProposalOut(BaseModel):
    """Step 1 of booking: show the summary, then confirm with the proposal_id. Nothing is booked yet."""

    proposal_id: str
    expires_at: str
    summary: str
    patient_id: str
    doctor_id: str
    doctor_name: str
    department: str
    appointment_type: str
    duration_minutes: int
    mode: str
    starts_at: str
    when: str
    replaces_appointment_id: str | None
    late_fee_usd: int


class PatientSummary(BaseModel):
    patient_id: str
    first_name: str
    last_name: str
    date_of_birth: date
