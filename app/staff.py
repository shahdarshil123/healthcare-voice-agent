"""What hospital staff see: the dashboard numbers, all appointments, a day's schedule, and patient records.

Read-only queries (changes go through app/appointments.py and app/proposals.py, which check the rules and write
the audit log). Doctors, departments and weekly schedules are READ-ONLY here on purpose: clinic.json is their single
source of truth (the assistant's answers and the documents come from it too), so they're changed there and
loaded with seed.py, never edited in the database alone.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import Date, String, cast, func, or_, select
from sqlalchemy.orm import Session

from app.appointments import HOSPITAL_TIME_ZONE
from app.clinic import CLINIC
from app.doctors import DEPARTMENT_NAMES
from app.models import Appointment, DoctorShift, Patient, User


def local_day(column):
    """The hospital-local date of a timestamp column, computed by PostgreSQL."""
    return cast(func.timezone(CLINIC["hospital"]["time_zone"], column), Date)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, datetime.min.time(), HOSPITAL_TIME_ZONE)
    return start, start + timedelta(days=1)


# ---------- Dashboard ----------

def dashboard(session: Session, now: datetime) -> dict:  # pylint: disable=too-many-locals  # one per figure
    """The numbers on the staff dashboard. Every figure is one small query."""
    today = now.astimezone(HOSPITAL_TIME_ZONE).date()
    today_start, today_end = day_bounds(today)
    month_ago = now - timedelta(days=30)
    count = func.count()  # pylint: disable=not-callable  # SQLAlchemy builds func.* at runtime

    today_by_status = dict(session.execute(
        select(Appointment.status, count).where(Appointment.starts_at >= today_start,
                                                Appointment.starts_at < today_end)
        .group_by(Appointment.status)).all())

    upcoming_7_days = session.scalar(select(count).select_from(Appointment).where(
        Appointment.status == "booked", Appointment.starts_at > now,
        Appointment.starts_at <= now + timedelta(days=7)))

    last_30 = dict(session.execute(
        select(Appointment.status, count).where(Appointment.starts_at > month_ago, Appointment.starts_at <= now)
        .group_by(Appointment.status)).all())
    attended, missed = last_30.get("completed", 0), last_30.get("no_show", 0)

    late_fees = session.scalar(select(func.coalesce(func.sum(Appointment.cancellation_fee_usd), 0)).where(
        Appointment.status == "cancelled", Appointment.cancelled_at > month_ago))
    cancellations = session.scalar(select(count).select_from(Appointment).where(
        Appointment.status == "cancelled", Appointment.cancelled_at > month_ago))

    by_department = session.execute(
        select(Appointment.department_id, count).where(
            Appointment.status == "booked", Appointment.starts_at > now,
            Appointment.starts_at <= now + timedelta(days=30))
        .group_by(Appointment.department_id).order_by(count.desc())).all()

    day = local_day(Appointment.starts_at).label("day")  # grouped by its name: PostgreSQL sees one expression
    per_day = dict(session.execute(
        select(day, count).where(
            Appointment.status == "booked", Appointment.starts_at >= today_start,
            Appointment.starts_at < today_start + timedelta(days=14))
        .group_by(day)).all())

    accounts = dict(session.execute(select(User.role, count).where(User.is_active).group_by(User.role)).all())

    return {
        "today": today,
        "today_by_status": today_by_status,
        "upcoming_7_days": upcoming_7_days,
        "last_30_days": {
            "completed": attended,
            "no_show": missed,
            "no_show_rate": round(missed / (attended + missed), 3) if attended + missed else None,
            "cancelled": cancellations,
            "late_fees_usd": int(late_fees),
        },
        "next_30_days_by_department": [{"department_id": department, "department": DEPARTMENT_NAMES[department],
                                        "booked": booked} for department, booked in by_department],
        "next_14_days": [{"day": day, "booked": per_day.get(day, 0)}
                         for day in (today + timedelta(days=offset) for offset in range(14))],
        "patients": session.scalar(select(count).select_from(Patient)),
        "active_accounts": accounts,
    }


# ---------- Appointments ----------

@dataclass
class AppointmentFilters:  # pylint: disable=too-many-instance-attributes  # one per search box
    day_from: date | None = None
    day_to: date | None = None
    doctor_id: str | None = None
    department_id: str | None = None
    patient_id: str | None = None
    status: str | None = None
    limit: int = 50
    offset: int = 0


def search_appointments(session: Session, filters: AppointmentFilters) -> tuple[list[tuple[Appointment, Patient]], int]:
    """Every appointment matching the filters, soonest first, with its patient."""
    query = select(Appointment, Patient).join(Patient, Patient.id == Appointment.patient_id)
    if filters.day_from:
        query = query.where(Appointment.starts_at >= day_bounds(filters.day_from)[0])
    if filters.day_to:
        query = query.where(Appointment.starts_at < day_bounds(filters.day_to)[1])
    for column, value in ((Appointment.doctor_id, filters.doctor_id),
                          (Appointment.department_id, filters.department_id),
                          (Appointment.patient_id, filters.patient_id), (Appointment.status, filters.status)):
        if value:
            query = query.where(column == value)
    total = session.scalar(select(func.count()).select_from(query.subquery()))  # pylint: disable=not-callable
    rows = session.execute(query.order_by(Appointment.starts_at).limit(filters.limit).offset(filters.offset)).all()
    return [(row.Appointment, row.Patient) for row in rows], total


def day_schedule(session: Session, day: date, department_id: str | None = None) -> list[dict]:
    """For each doctor working that day: their shifts, and the appointments booked in them (with patients)."""
    start, end = day_bounds(day)
    doctors = [doctor for doctor in CLINIC["doctors"]
               if department_id in (None, doctor["department_id"])]
    shifts = session.scalars(select(DoctorShift).where(DoctorShift.weekday == day.weekday())
                             .order_by(DoctorShift.starts)).all()
    rows = session.execute(select(Appointment, Patient).join(Patient, Patient.id == Appointment.patient_id).where(
        Appointment.starts_at >= start, Appointment.starts_at < end).order_by(Appointment.starts_at)).all()

    schedule = []
    for doctor in doctors:
        doctor_shifts = [shift for shift in shifts if shift.doctor_id == doctor["id"]]
        appointments = [(row.Appointment, row.Patient) for row in rows if row.Appointment.doctor_id == doctor["id"]]
        if doctor_shifts or appointments:
            schedule.append({"doctor": doctor, "shifts": doctor_shifts, "appointments": appointments})
    return schedule


# ---------- Patients ----------

def search_patients(session: Session, text: str | None, limit: int, offset: int) -> tuple[list[Patient], int]:
    """Patients whose ID or name contains the text (any capitals), sorted by last name."""
    query = select(Patient)
    if text:
        like = f"%{text.strip()}%"
        query = query.where(or_(Patient.id.ilike(like), Patient.first_name.ilike(like),
                                Patient.last_name.ilike(like),
                                (Patient.first_name + " " + Patient.last_name).ilike(like),
                                cast(Patient.date_of_birth, String).ilike(like)))
    total = session.scalar(select(func.count()).select_from(query.subquery()))  # pylint: disable=not-callable
    patients = session.scalars(query.order_by(Patient.last_name, Patient.first_name).limit(limit).offset(offset))
    return list(patients), total


def account_of(session: Session, patient_id: str) -> User | None:
    return session.scalars(select(User).where(User.patient_id == patient_id)).one_or_none()
