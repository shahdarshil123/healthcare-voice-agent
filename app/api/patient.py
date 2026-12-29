"""The logged-in patient's own things: profile, children, appointments, booking, rescheduling and cancelling.

Every endpoint takes a PatientUser (app/api/deps.py), so only patient accounts get in (403 for staff and admins:
they get their own endpoints in Part D). WHO the patient is always comes from their login, never from the request.
A patient may act for themselves, or for a child under 18 they are the guardian of.

Booking takes two steps, exactly like the AI assistant's tools:
    1. POST /api/me/booking-proposals                        -> a summary and a proposal_id (nothing booked)
    2. POST /api/me/booking-proposals/{proposal_id}/confirm  -> booked
Rescheduling is the same, starting from POST /api/me/appointments/{id}/reschedule-proposals.
Cancelling: GET .../cancellation shows the fee (if any) first, then POST .../cancel.

The services commit nothing: each endpoint commits once at the end, so an action and its audit line are saved
together, or (on any error) not at all.
"""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, NaiveDatetime

from app import appointments, patients, proposals
from app.api.deps import Database, PatientUser
from app.api.schemas import AppointmentOut, Page, PatientSummary, ProposalOut
from app.appointments import HOSPITAL_TIME_ZONE, Actor, actor_for_user, age_on
from app.audit import request_info
from app.availability_lookup import current_time
from app.clinic_info import describe_proposal, in_hospital_time
from app.models import User

router = APIRouter(prefix="/api/me", tags=["patient"])

AppointmentIdPath = Annotated[str, Path(pattern=r"^A-\d{4,}$", description="e.g. A-1001")]
ProposalIdPath = Annotated[str, Path(pattern=r"^prop-[\w-]{10,40}$")]
Mode = Literal["in_person", "telehealth"]
# A start time, either with its offset (2026-10-27T09:00-07:00) or without (read as hospital time).
StartTime = Annotated[AwareDatetime | NaiveDatetime, Field(description="e.g. 2026-10-27T09:00 (hospital time)")]


def as_actor(user: User) -> Actor:
    return actor_for_user(user)


# ---------- Profile ----------

class ProfileOut(BaseModel):
    patient_id: str
    first_name: str
    last_name: str
    date_of_birth: date
    phone: str
    email: str  # the CONTACT email (the login email is in /api/auth/me)
    preferred_language: str
    insurance_plan: str | None
    insurance_member_id: str | None
    insurance_accepted: bool  # False: the plan isn't accepted here (pay yourself, or change the plan)


class ProfileUpdate(BaseModel):
    """Send only the fields to change. Name and date of birth can only be corrected by the front desk."""

    model_config = ConfigDict(extra="forbid")  # e.g. "first_name" is refused with a clear error, not ignored

    phone: str | None = Field(default=None, max_length=20)
    email: EmailStr | None = None
    preferred_language: str | None = Field(default=None, min_length=2, max_length=50)
    insurance_plan: str | None = Field(default=None, max_length=100)
    insurance_member_id: str | None = Field(default=None, max_length=50)


def profile_of(patient) -> ProfileOut:
    return ProfileOut(
        patient_id=patient.id, first_name=patient.first_name, last_name=patient.last_name,
        date_of_birth=patient.date_of_birth, phone=patient.phone, email=patient.email,
        preferred_language=patient.preferred_language, insurance_plan=patient.insurance_plan,
        insurance_member_id=patient.insurance_member_id,
        insurance_accepted=patient.insurance_plan in patients.ACCEPTED_INSURANCE,
    )


@router.get("/profile")
def get_profile(user: PatientUser, db: Database) -> ProfileOut:
    return profile_of(patients.get_own_patient(db, as_actor(user)))


@router.patch("/profile")
def update_profile(changes: ProfileUpdate, user: PatientUser, request: Request, db: Database) -> ProfileOut:
    sent = changes.model_dump(exclude_unset=True)  # only the fields actually sent (an explicit null clears)
    for required in ("phone", "email", "preferred_language"):
        if required in sent and sent[required] is None:
            raise patients.InvalidProfile(f"{required.replace('_', ' ').capitalize()} can't be empty.")
    patient = patients.update_own_profile(db, as_actor(user), sent, info=request_info(request))
    db.commit()
    return profile_of(patient)


class DependentOut(PatientSummary):
    age: int


@router.get("/dependents")
def list_dependents(user: PatientUser, db: Database) -> list[DependentOut]:
    """The children under 18 you are the guardian of. You can see and book their appointments."""
    now = current_time()
    today = now.astimezone(HOSPITAL_TIME_ZONE).date()
    return [DependentOut(patient_id=child.id, first_name=child.first_name, last_name=child.last_name,
                         date_of_birth=child.date_of_birth, age=age_on(child.date_of_birth, today))
            for child in appointments.dependents_of(db, as_actor(user), now)]


# ---------- Appointments ----------

@router.get("/appointments")
def list_my_appointments(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # query parameters
    user: PatientUser,
    db: Database,
    when: Literal["upcoming", "past", "all"] = "upcoming",
    status_filter: Annotated[Literal["booked", "cancelled", "completed", "no_show"] | None,
                             Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[AppointmentOut]:
    """Your appointments and your children's. Upcoming: soonest first. Past and all: most recent first."""
    now = current_time()
    items, total = appointments.list_appointments(db, as_actor(user), now, when=when, status=status_filter,
                                                  limit=limit, offset=offset)
    return Page[AppointmentOut](items=[AppointmentOut.of(item, now) for item in items], total=total,
                                limit=limit, offset=offset)


@router.get("/appointments/{appointment_id}")
def get_my_appointment(appointment_id: AppointmentIdPath, user: PatientUser, db: Database) -> AppointmentOut:
    now = current_time()
    return AppointmentOut.of(appointments.get_appointment(db, as_actor(user), appointment_id, now), now)


# ---------- Booking (two steps) ----------

class BookingRequest(BaseModel):
    doctor_id: str = Field(pattern=r"^dr-[a-z-]+$")
    appointment_type: str = Field(pattern=r"^[a-z_]+$", max_length=40)
    starts_at: StartTime
    mode: Mode = "in_person"
    patient_id: str | None = Field(default=None, pattern=r"^P-\d{4}$",
                                   description="Leave out to book for yourself; set it to book for your child.")


class RescheduleRequest(BaseModel):
    starts_at: StartTime
    mode: Mode | None = None  # leave out to keep the current one


class BookingOut(BaseModel):
    appointment: AppointmentOut
    replaced_appointment: AppointmentOut | None  # for a reschedule: the old appointment, now cancelled
    late_fee_usd: int


@router.post("/booking-proposals", status_code=status.HTTP_201_CREATED)
def propose_booking(body: BookingRequest, user: PatientUser, db: Database) -> ProposalOut:
    """Step 1: check a booking and get a summary to show. NOTHING is booked until it's confirmed."""
    actor = as_actor(user)
    proposal = proposals.propose_booking(
        db, actor, patient_id=body.patient_id or actor.patient_id, doctor_id=body.doctor_id,
        appointment_type=body.appointment_type, starts_at=in_hospital_time(body.starts_at), mode=body.mode,
        now=current_time())
    db.commit()
    return ProposalOut(**describe_proposal(proposal))


@router.post("/appointments/{appointment_id}/reschedule-proposals", status_code=status.HTTP_201_CREATED)
def propose_reschedule(appointment_id: AppointmentIdPath, body: RescheduleRequest, user: PatientUser,
                       db: Database) -> ProposalOut:
    """Step 1 of moving an appointment (same doctor and type). Shows the late fee, if moving it now has one."""
    proposal = proposals.propose_reschedule(db, as_actor(user), appointment_id=appointment_id,
                                            starts_at=in_hospital_time(body.starts_at), mode=body.mode,
                                            now=current_time())
    db.commit()
    return ProposalOut(**describe_proposal(proposal))


@router.post("/booking-proposals/{proposal_id}/confirm")
def confirm_booking(proposal_id: ProposalIdPath, user: PatientUser, request: Request, db: Database) -> BookingOut:
    """Step 2: book exactly what was proposed (and, for a reschedule, cancel the old appointment).

    Safe to send twice: the second time returns the same booking.
    """
    now = current_time()
    result = proposals.confirm_booking(db, as_actor(user), proposal_id, now, info=request_info(request))
    db.commit()
    return BookingOut(appointment=AppointmentOut.of(result.appointment, now),
                      replaced_appointment=AppointmentOut.of(result.replaced, now) if result.replaced else None,
                      late_fee_usd=result.late_fee_usd)


# ---------- Cancelling ----------

class CancellationTermsOut(BaseModel):
    appointment_id: str
    late: bool
    fee_usd: int
    notice_hours: int
    message: str


class CancellationOut(BaseModel):
    appointment: AppointmentOut
    late_fee_usd: int


@router.get("/appointments/{appointment_id}/cancellation")
def cancellation_terms(appointment_id: AppointmentIdPath, user: PatientUser, db: Database) -> CancellationTermsOut:
    """What cancelling (or moving) this appointment right now would cost. Changes nothing."""
    terms = appointments.cancellation_terms(db, as_actor(user), appointment_id, current_time())
    message = (f"This is less than {terms.notice_hours} hours before the appointment, so the late cancellation "
               f"fee of ${terms.fee_usd} applies." if terms.late
               else "There is no fee for cancelling this appointment.")
    return CancellationTermsOut(appointment_id=appointment_id, late=terms.late, fee_usd=terms.fee_usd,
                                notice_hours=terms.notice_hours, message=message)


@router.post("/appointments/{appointment_id}/cancel")
def cancel(appointment_id: AppointmentIdPath, user: PatientUser, request: Request, db: Database) -> CancellationOut:
    now = current_time()
    cancellation = appointments.cancel_appointment(db, as_actor(user), appointment_id, now,
                                                   info=request_info(request))
    db.commit()
    return CancellationOut(appointment=AppointmentOut.of(cancellation.appointment, now),
                           late_fee_usd=cancellation.fee_usd)
