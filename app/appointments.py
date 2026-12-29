"""Booking, viewing, and cancelling appointments: the business rules, on top of the database's guarantees.

Who may do what: every function takes an Actor, the person making the request. An Actor can only be created
by authenticate() (patient ID + date of birth, used once when a patient creates their account) or
actor_for_user() (a logged-in patient account, checked by app/auth.py), so knowing someone's patient ID is never
enough. An actor may act for themselves, or for a patient they are the guardian of while that patient is under 18.

Where rules live (see docs/appointments.md):
- PostgreSQL guarantees: no overlapping bookings (doctor or patient), duration matches the appointment type,
  the doctor exists and belongs to the department, valid status values, synthetic contact details only.
- This module checks everything else: authorization, shifts, booking window, new-patient rule,
  telehealth, the booking limit, idempotency, and cancellation fees.

These functions never commit: the caller decides when the transaction ends (all-or-nothing).
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Row, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.clinic import CLINIC
from app.audit import RequestInfo, record
from app.errors import AppError
from app.models import (Appointment, AppointmentType, Department, Doctor, DoctorShift, Patient, User,
                        appointment_number)

HOSPITAL_TIME_ZONE = ZoneInfo(CLINIC["hospital"]["time_zone"])
POLICIES = CLINIC["policies"]
SLOT_MINUTES = POLICIES["slot_interval_minutes"]  # appointments start on this grid: :00, :15, :30, :45
ADULT_AGE = 18


# ---------- Errors: each has a stable code, so an API can turn it into the right response ----------
# They are AppErrors (app/errors.py), so the web API answers each with its HTTP status in the standard error format,
# and the MCP tools report the same code and message.

class AppointmentError(AppError):
    code = "appointment_error"


class AuthenticationFailed(AppointmentError):
    status_code = 401
    code = "authentication_failed"


class NotAuthorized(AppointmentError):
    status_code = 403
    code = "not_authorized"


class DoctorNotFound(AppointmentError):
    status_code = 404
    code = "doctor_not_found"


class AppointmentNotFound(AppointmentError):
    status_code = 404
    code = "appointment_not_found"


class InvalidAppointmentType(AppointmentError):
    status_code = 422
    code = "invalid_appointment_type"


class InvalidTime(AppointmentError):
    status_code = 422
    code = "invalid_time"


class OutsideSchedule(AppointmentError):
    status_code = 422
    code = "outside_schedule"


class SlotUnavailable(AppointmentError):
    status_code = 409
    code = "slot_unavailable"


class NotAcceptingNewPatients(AppointmentError):
    status_code = 409
    code = "not_accepting_new_patients"


class TelehealthNotAvailable(AppointmentError):
    status_code = 422
    code = "telehealth_not_available"


class BookingLimitReached(AppointmentError):
    status_code = 409
    code = "booking_limit_reached"


class InvalidTransition(AppointmentError):
    status_code = 409
    code = "invalid_transition"


# ---------- Who is asking ----------

_PROOF = object()  # private: only authenticate() and actor_for_user() use it, so only they can create an Actor


@dataclass(frozen=True)
class Actor:
    """The verified person making a request. Create one with authenticate() or actor_for_user(), never directly."""

    patient_id: str
    verified_by: str
    user_id: int | None = None  # the login account, if any (for the audit log)
    _proof: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self._proof is not _PROOF:
            raise TypeError("An Actor can only be created by authenticate(): a patient ID alone proves nothing.")


def authenticate(session: Session, patient_id: str, date_of_birth: date) -> Actor:
    """Verify identity with patient ID AND date of birth. Later phases can add stronger methods."""
    patient = session.get(Patient, patient_id)
    if patient is None or patient.date_of_birth != date_of_birth:
        # The same message either way, so a caller can't discover which patient IDs exist.
        raise AuthenticationFailed("The patient ID and date of birth don't match our records.")
    return Actor(patient_id=patient.id, verified_by="patient_id+date_of_birth", _proof=_PROOF)


def actor_for_user(user: User) -> Actor:
    """The actor for a logged-in PATIENT account (already checked by app/auth.py: valid token, active account).

    This is how the tools learn who is asking: from the server-checked login, never from a patient ID typed in a
    conversation or chosen by an LLM.
    """
    if user.role != "patient" or user.patient_id is None:
        raise NotAuthorized("Only patient accounts can manage appointments this way.")
    return Actor(patient_id=user.patient_id, verified_by="login", user_id=user.id, _proof=_PROOF)


STAFF_ROLES = ("staff", "admin")


def actor_for_staff(user: User, patient_id: str) -> Actor:
    """A staff member (front desk) acting ON BEHALF OF a patient: booking, moving or cancelling for them.

    The appointment rules are the patient's rules; the audit log records the staff member (user_id).
    """
    if user.role not in STAFF_ROLES:
        raise NotAuthorized("Only hospital staff can act on behalf of a patient.")
    return Actor(patient_id=patient_id, verified_by="staff", user_id=user.id, _proof=_PROOF)


def age_on(birthday: date, day: date) -> int:
    return day.year - birthday.year - ((day.month, day.day) < (birthday.month, birthday.day))


def authorize(session: Session, actor: Actor, patient_id: str, now: datetime) -> Patient:
    """Return the patient if the actor may act for them: themselves, or as guardian of a minor."""
    patient = session.get(Patient, patient_id)
    if patient is not None:
        if actor.patient_id == patient.id:
            return patient
        is_minor = age_on(patient.date_of_birth, now.astimezone(HOSPITAL_TIME_ZONE).date()) < ADULT_AGE
        if patient.guardian_id == actor.patient_id and is_minor:
            return patient
    raise NotAuthorized("You can only manage your own appointments, or those of a child you are the guardian of.")


# ---------- Booking ----------

def check_within_shift(session: Session, doctor: Doctor, starts_at: datetime, duration_minutes: int) -> None:
    local_start = starts_at.astimezone(HOSPITAL_TIME_ZONE)
    local_end = local_start + timedelta(minutes=duration_minutes)
    shifts = session.scalars(select(DoctorShift).where(DoctorShift.doctor_id == doctor.id,
                                                       DoctorShift.weekday == local_start.weekday())).all()
    fits = any(local_end.date() == local_start.date()
               and shift.starts <= local_start.time() and local_end.time() <= shift.ends for shift in shifts)
    if not fits:
        hours = ", ".join(f"{s.starts:%H:%M}-{s.ends:%H:%M}" for s in shifts) or "no hours"
        raise OutsideSchedule(f"{doctor.name} works {hours} on {local_start:%A}s. A {duration_minutes}-minute "
                              f"appointment at {local_start:%H:%M} doesn't fit.")


def constraint_name(error: IntegrityError) -> str:
    """Which database rule rejected the change, e.g. "no_double_booking_doctor"."""
    diagnostics = getattr(error.orig, "diag", None)
    return getattr(diagnostics, "constraint_name", "") or ""


def create_appointment(
    session: Session,
    actor: Actor,
    *,
    patient_id: str,
    doctor_id: str,
    appointment_type: str,
    starts_at: datetime,
    now: datetime,
    mode: str = "in_person",
    idempotency_key: str | None = None,
) -> Appointment:
    """Book an appointment. Raises an AppointmentError explaining why if it isn't allowed."""
    if starts_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("starts_at and now must include a time zone")
    authorize(session, actor, patient_id, now)
    # Lock the patient's row until this transaction ends, so two simultaneous bookings for the same patient
    # take turns (otherwise both could pass the booking-limit check at once).
    session.execute(select(Patient.id).where(Patient.id == patient_id).with_for_update())

    # The same request sent again (e.g. after a network timeout) returns the first booking instead of a second.
    if idempotency_key:
        earlier = session.scalar(select(Appointment).where(Appointment.idempotency_key == idempotency_key))
        if earlier is not None:
            if earlier.patient_id != patient_id:
                raise NotAuthorized("That request key belongs to another booking.")
            return earlier

    doctor, department, kind = find_doctor_and_type(session, doctor_id, appointment_type)
    # Bookings with the same doctor take turns too. Otherwise two simultaneous inserts for one slot can each wait
    # for the other's overlap check, and PostgreSQL aborts one with "deadlock detected" instead of a clean
    # "slot unavailable". NO KEY UPDATE: it doesn't block the doctor foreign-key checks of other inserts.
    session.execute(select(Doctor.id).where(Doctor.id == doctor.id).with_for_update(key_share=True))
    check_booking_rules(session, patient_id=patient_id, doctor=doctor, department=department, kind=kind,
                        starts_at=starts_at, mode=mode, now=now)
    return save_new_appointment(session, doctor, Appointment(
        id=f"A-{session.scalar(appointment_number.next_value()):04d}",
        patient_id=patient_id, doctor_id=doctor.id, department_id=department.id,
        appointment_type=appointment_type, duration_minutes=kind.duration_minutes,
        starts_at=starts_at, ends_at=starts_at + timedelta(minutes=kind.duration_minutes),
        mode=mode, status="booked", booked_by_patient_id=actor.patient_id, idempotency_key=idempotency_key,
    ))


def find_doctor_and_type(session: Session, doctor_id: str,
                         appointment_type: str) -> tuple[Doctor, Department, AppointmentType]:
    doctor = session.get(Doctor, doctor_id)
    if doctor is None:
        raise DoctorNotFound(f"There is no doctor with the ID {doctor_id!r}.")
    department = session.get(Department, doctor.department_id)
    assert department is not None  # guaranteed by the foreign key
    kind = session.get(AppointmentType, (department.id, appointment_type))
    if kind is None:
        valid = session.scalars(select(AppointmentType.type).where(AppointmentType.department_id == department.id))
        raise InvalidAppointmentType(f"{department.name} offers: {', '.join(valid)}. Not {appointment_type!r}.")
    return doctor, department, kind


def check_booking_rules(session: Session, *, patient_id: str, doctor: Doctor, department: Department,
                        kind: AppointmentType, starts_at: datetime, mode: str, now: datetime,
                        ignore_appointment_id: str | None = None) -> None:
    """The rules the database can't check by itself. Raises an AppointmentError for the first one broken.

    ignore_appointment_id: an appointment being rescheduled, which won't count towards the booking limit.
    """
    if starts_at <= now:
        raise InvalidTime("Appointments can't be booked in the past.")
    if starts_at > now + timedelta(days=POLICIES["booking_window_days"]):
        raise InvalidTime(f"Appointments can be booked at most {POLICIES['booking_window_days']} days ahead.")
    local = starts_at.astimezone(HOSPITAL_TIME_ZONE)
    if local.minute % SLOT_MINUTES or local.second or local.microsecond:
        raise InvalidTime(f"Appointments start every {SLOT_MINUTES} minutes (for example 08:00, 08:15, 08:30), "
                          f"not at {local:%H:%M}.")
    check_within_shift(session, doctor, starts_at, kind.duration_minutes)
    if mode == "telehealth" and not department.telehealth_available:
        raise TelehealthNotAvailable(f"{department.name} doesn't offer telehealth appointments.")
    if kind.type == "new_patient" and not doctor.accepting_new_patients:
        raise NotAcceptingNewPatients(f"{doctor.name} isn't accepting new patients.")
    limit = POLICIES["max_appointments_booked_per_patient"]
    # SQLAlchemy builds func.count at runtime, which Pylint can't see.
    # pylint: disable-next=not-callable
    upcoming = session.scalar(select(func.count()).select_from(Appointment).where(
        Appointment.patient_id == patient_id, Appointment.status == "booked", Appointment.starts_at > now,
        Appointment.id != (ignore_appointment_id or "")))
    if upcoming >= limit:
        raise BookingLimitReached(f"A patient can have at most {limit} upcoming appointments.")


# Database rules that reject a new appointment, and what they mean for the person booking.
SLOT_CONFLICTS = {
    "no_double_booking_doctor": "{doctor} already has an appointment at that time.",
    "no_overlapping_patient_appointments": "You already have another appointment at that time.",
    "appointments_idempotency_key_key": "This booking request is already being processed.",  # sent twice at once
}


def save_new_appointment(session: Session, doctor: Doctor, appointment: Appointment) -> Appointment:
    """Insert the appointment. The database has the final say on overlaps, even for simultaneous requests."""
    # A savepoint: if the database rejects this row, only the insert is undone, not the caller's whole transaction.
    try:
        with session.begin_nested():
            session.add(appointment)
    except IntegrityError as error:
        message = SLOT_CONFLICTS.get(constraint_name(error))
        if message is None:
            raise
        raise SlotUnavailable(message.format(doctor=doctor.name)) from error
    return appointment


# ---------- Availability (read-only) ----------

@dataclass(frozen=True)
class Availability:
    """The free start times for one doctor, one appointment type, and one day."""

    doctor_id: str
    doctor_name: str
    appointment_type: str
    duration_minutes: int
    day: date
    slots: list[datetime]  # time-zone-aware start times, earliest first


def get_doctor_availability(session: Session, *, doctor_id: str, appointment_type: str, day: date,
                            now: datetime, ignore_appointment_id: str | None = None) -> Availability:
    """Free start times for an appointment with a doctor on one day (hospital local date).

    A slot is free if the whole appointment fits inside one of the doctor's shifts, starts on the
    slot grid, is in the booking window, and doesn't overlap any of the doctor's BOOKED appointments.
    These are exactly the times create_appointment() would accept for this doctor.

    Needs no Actor: it reveals only free times, never who is booked when. Read-only.
    ignore_appointment_id: treat this appointment's time as free (when moving it, its own time is available).
    """
    doctor, _, kind = find_doctor_and_type(session, doctor_id, appointment_type)
    day_start = datetime.combine(day, datetime.min.time(), HOSPITAL_TIME_ZONE)
    booked = session.execute(select(Appointment.starts_at, Appointment.ends_at).where(
        Appointment.doctor_id == doctor.id, Appointment.status == "booked",
        Appointment.id != (ignore_appointment_id or ""),
        Appointment.starts_at < day_start + timedelta(days=1), Appointment.ends_at > day_start)).all()
    shifts = session.scalars(select(DoctorShift).where(DoctorShift.doctor_id == doctor.id,
                                                       DoctorShift.weekday == day.weekday())
                             .order_by(DoctorShift.starts)).all()
    window = (now, now + timedelta(days=POLICIES["booking_window_days"]))
    slots = [start for shift in shifts
             for start in free_starts_in_shift(day, shift, timedelta(minutes=kind.duration_minutes), booked, window)]
    return Availability(doctor.id, doctor.name, appointment_type, kind.duration_minutes, day, slots)


def free_starts_in_shift(day: date, shift: DoctorShift, length: timedelta, booked: Sequence[Row],
                         window: tuple[datetime, datetime]) -> list[datetime]:
    """Grid start times in one shift where the whole appointment fits and overlaps nothing booked.

    `booked` holds (starts_at, ends_at) rows of the doctor's booked appointments that day.
    """
    starts = []
    start = datetime.combine(day, shift.starts, HOSPITAL_TIME_ZONE)
    shift_end = datetime.combine(day, shift.ends, HOSPITAL_TIME_ZONE)
    while start + length <= shift_end:
        free = all(start >= taken_end or start + length <= taken_start for taken_start, taken_end in booked)
        if window[0] < start <= window[1] and free:
            starts.append(start)
        start += timedelta(minutes=SLOT_MINUTES)
    return starts


def find_next_available(session: Session, *, doctor_id: str, appointment_type: str, now: datetime,
                        limit: int = 5, days_ahead: int = 14) -> list[datetime]:
    """The next `limit` free start times with a doctor, searching up to `days_ahead` days from today."""
    today = now.astimezone(HOSPITAL_TIME_ZONE).date()
    found: list[datetime] = []
    for offset in range(days_ahead + 1):
        day_slots = get_doctor_availability(session, doctor_id=doctor_id, appointment_type=appointment_type,
                                            day=today + timedelta(days=offset), now=now).slots
        found += day_slots[:limit - len(found)]
        if len(found) == limit:
            break
    return found


# ---------- Viewing and cancelling ----------

def get_appointment(session: Session, actor: Actor, appointment_id: str, now: datetime) -> Appointment:
    """An appointment the actor may see. Someone else's is reported as not found, without confirming it exists."""
    appointment = session.get(Appointment, appointment_id)
    if appointment is None:
        raise AppointmentNotFound(f"No appointment {appointment_id!r} was found for you.")
    try:
        authorize(session, actor, appointment.patient_id, now)
    except NotAuthorized:
        raise AppointmentNotFound(f"No appointment {appointment_id!r} was found for you.") from None
    return appointment


def dependents_of(session: Session, actor: Actor, now: datetime) -> list[Patient]:
    """The children under 18 the actor is the guardian of: the only other patients they may act for."""
    today = now.astimezone(HOSPITAL_TIME_ZONE).date()
    children = session.scalars(select(Patient).where(Patient.guardian_id == actor.patient_id)
                               .order_by(Patient.date_of_birth)).all()
    return [child for child in children if age_on(child.date_of_birth, today) < ADULT_AGE]


def visible_patient_ids(session: Session, actor: Actor, now: datetime) -> list[str]:
    return [actor.patient_id] + [child.id for child in dependents_of(session, actor, now)]


def list_upcoming_appointments(session: Session, actor: Actor, now: datetime) -> list[Appointment]:
    """The actor's booked, future appointments, plus those of any child under 18 they are the guardian of."""
    return list(session.scalars(select(Appointment).where(
        Appointment.patient_id.in_(visible_patient_ids(session, actor, now)), Appointment.status == "booked",
        Appointment.starts_at > now).order_by(Appointment.starts_at)))


def list_appointments(session: Session, actor: Actor, now: datetime, *, when: str = "upcoming",
                      status: str | None = None, limit: int = 20, offset: int = 0) -> tuple[list[Appointment], int]:
    """One page of the actor's (and their children's) appointments, and how many there are in total.

    when: "upcoming" (soonest first), "past" (most recent first), or "all" (most recent first).
    """
    query = select(Appointment).where(Appointment.patient_id.in_(visible_patient_ids(session, actor, now)))
    if when == "upcoming":
        query = query.where(Appointment.starts_at > now).order_by(Appointment.starts_at)
    elif when == "past":
        query = query.where(Appointment.starts_at <= now).order_by(Appointment.starts_at.desc())
    else:
        query = query.order_by(Appointment.starts_at.desc())
    if status:
        query = query.where(Appointment.status == status)
    total = session.scalar(select(func.count()).select_from(query.subquery()))  # pylint: disable=not-callable
    return list(session.scalars(query.limit(limit).offset(offset))), total


@dataclass(frozen=True)
class Cancellation:
    appointment: Appointment
    fee_usd: int  # late cancellation fee, 0 if cancelled with enough notice


@dataclass(frozen=True)
class CancellationTerms:
    """What cancelling (or rescheduling) this appointment right now would cost. Shown BEFORE the user decides."""

    appointment: Appointment
    late: bool
    fee_usd: int
    notice_hours: int


def cancellation_terms(session: Session, actor: Actor, appointment_id: str, now: datetime) -> CancellationTerms:
    """Check the appointment can be cancelled now, and what it would cost. Changes nothing.

    The same terms apply to rescheduling: the clinic's policy counts a late reschedule as a late cancellation.
    """
    appointment = get_appointment(session, actor, appointment_id, now)
    if appointment.status != "booked":
        raise InvalidTransition(f"Appointment {appointment_id} is {appointment.status}, so it can't be changed.")
    if appointment.starts_at <= now:
        raise InvalidTransition("An appointment that has already started can't be cancelled or moved.")
    notice_hours = POLICIES["cancellation_notice_hours"]
    late = appointment.starts_at - now < timedelta(hours=notice_hours)
    return CancellationTerms(appointment, late, POLICIES["late_cancellation_fee_usd"] if late else 0, notice_hours)


def mark_cancelled(appointment: Appointment, now: datetime, fee_usd: int) -> None:
    appointment.status = "cancelled"
    appointment.cancelled_at = now
    appointment.cancellation_fee_usd = fee_usd


class FeeWaiverNotAllowed(AppointmentError):
    status_code = 422
    code = "fee_waiver_not_allowed"


def cancel_appointment(session: Session, actor: Actor, appointment_id: str, now: datetime, *,
                       info: RequestInfo | None = None, waive_fee_reason: str | None = None) -> Cancellation:
    """Cancel a booked, future appointment. Less than the notice period before it means a late fee.

    Staff may waive the fee, but only for a reason the clinic's policy lists (clinic.json: fee_waiver_reasons).
    Written to the audit log in the same transaction, whichever channel (website or AI tools) asked.
    """
    terms = cancellation_terms(session, actor, appointment_id, now)
    fee = terms.fee_usd
    if waive_fee_reason is not None:
        if actor.verified_by != "staff":
            raise FeeWaiverNotAllowed("Only hospital staff can waive a late cancellation fee.")
        if waive_fee_reason not in POLICIES["fee_waiver_reasons"]:
            raise FeeWaiverNotAllowed(f"A fee can be waived for: {', '.join(POLICIES['fee_waiver_reasons'])}.")
        fee = 0
    mark_cancelled(terms.appointment, now, fee)
    record(session, "appointment.cancel", actor_user_id=actor.user_id, target_type="appointment",
           target_id=appointment_id, info=info, patient_id=terms.appointment.patient_id, late_fee_usd=fee,
           **({"fee_waived": waive_fee_reason} if waive_fee_reason and terms.fee_usd else {}))
    session.flush()
    return Cancellation(terms.appointment, fee)


ATTENDANCE_STATUSES = ("completed", "no_show")


def record_attendance(session: Session, appointment_id: str, status: str, now: datetime, *,
                      staff_user_id: int, info: RequestInfo | None = None) -> Appointment:
    """Staff: mark a booked appointment as completed or no-show, once it has started. The caller commits."""
    if status not in ATTENDANCE_STATUSES:
        raise InvalidTransition(f"An appointment can be marked as: {', '.join(ATTENDANCE_STATUSES)}.")
    appointment = session.get(Appointment, appointment_id)
    if appointment is None:
        raise AppointmentNotFound(f"There is no appointment {appointment_id!r}.")
    if appointment.status != "booked":
        raise InvalidTransition(f"Appointment {appointment_id} is {appointment.status}, not booked.")
    if appointment.starts_at > now:
        raise InvalidTransition("An appointment can only be marked once its start time has passed.")
    appointment.status = status
    record(session, f"appointment.{status}", actor_user_id=staff_user_id, target_type="appointment",
           target_id=appointment_id, info=info, patient_id=appointment.patient_id)
    session.flush()
    return appointment
