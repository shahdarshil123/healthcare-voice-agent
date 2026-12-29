"""Staff endpoints (/api/staff): the dashboard, all appointments, the day's schedule, patients, and front-desk
booking. Every endpoint takes a StaffUser, so staff AND admins get in (patients get 403).

Front-desk booking uses the patient's own rules (the same two steps as the portal), acting ON BEHALF OF the
patient; the audit log records which staff member did it.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request, status
from pydantic import BaseModel, Field

from app import appointments, proposals, staff
from app.api.deps import Database, StaffUser
from app.api.schemas import (AppointmentOut, Page, PatientSummary, ProposalOut, RescheduleRequest, StartTime,
                             reschedule_proposal)
from app.appointments import HOSPITAL_TIME_ZONE, POLICIES, AppointmentNotFound, actor_for_staff, age_on
from app.audit import request_info
from app.availability_lookup import current_time
from app.clinic_info import describe_doctor, describe_proposal, in_hospital_time
from app.errors import AppError
from app.models import Appointment, BookingProposal, Patient
from app.patients import ACCEPTED_INSURANCE
from app.security import utc_now

router = APIRouter(prefix="/api/staff", tags=["staff"])

AppointmentIdPath = Annotated[str, Path(pattern=r"^A-\d{4,}$")]
PatientIdPath = Annotated[str, Path(pattern=r"^P-\d{4}$")]
Status = Literal["booked", "cancelled", "completed", "no_show"]


class PatientNotFound(AppError):
    status_code = 404
    code = "patient_not_found"


def existing_patient(db, patient_id: str) -> Patient:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise PatientNotFound(f"There is no patient {patient_id}.")
    return patient


class StaffAppointmentOut(AppointmentOut):
    patient_name: str

    @classmethod
    def with_patient(cls, appointment: Appointment, patient: Patient, now: datetime) -> "StaffAppointmentOut":
        return cls(**AppointmentOut.of(appointment, now).model_dump(),
                   patient_name=f"{patient.first_name} {patient.last_name}")


# ---------- Dashboard ----------

class DepartmentCount(BaseModel):
    department_id: str
    department: str
    booked: int


class DayCount(BaseModel):
    day: date
    booked: int


class Last30Days(BaseModel):
    completed: int
    no_show: int
    no_show_rate: float | None
    cancelled: int
    late_fees_usd: int


class DashboardOut(BaseModel):
    today: date
    today_by_status: dict[str, int]
    upcoming_7_days: int
    last_30_days: Last30Days
    next_30_days_by_department: list[DepartmentCount]
    next_14_days: list[DayCount]
    patients: int
    active_accounts: dict[str, int]


@router.get("/dashboard")
def get_dashboard(_staff: StaffUser, db: Database) -> DashboardOut:
    return DashboardOut(**staff.dashboard(db, current_time()))


# ---------- Appointments ----------

@router.get("/appointments")
def list_appointments(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # query parameters
    _staff: StaffUser,
    db: Database,
    day_from: date | None = None,
    day_to: date | None = None,
    doctor_id: str | None = None,
    department_id: str | None = None,
    patient_id: str | None = None,
    status_filter: Annotated[Status | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[StaffAppointmentOut]:
    """All appointments, soonest first. Filter by days (hospital dates), doctor, department, patient, status."""
    now = current_time()
    rows, total = staff.search_appointments(db, staff.AppointmentFilters(
        day_from=day_from, day_to=day_to, doctor_id=doctor_id, department_id=department_id, patient_id=patient_id,
        status=status_filter, limit=limit, offset=offset))
    return Page[StaffAppointmentOut](items=[StaffAppointmentOut.with_patient(a, p, now) for a, p in rows],
                                     total=total, limit=limit, offset=offset)


@router.get("/appointments/{appointment_id}")
def get_appointment(appointment_id: AppointmentIdPath, _staff: StaffUser, db: Database) -> StaffAppointmentOut:
    found = db.get(Appointment, appointment_id)
    if found is None:
        raise AppointmentNotFound(f"There is no appointment {appointment_id}.")
    return StaffAppointmentOut.with_patient(found, db.get(Patient, found.patient_id), current_time())


class AttendanceRequest(BaseModel):
    status: Literal["completed", "no_show"]


@router.post("/appointments/{appointment_id}/attendance")
def record_attendance(appointment_id: AppointmentIdPath, body: AttendanceRequest, user: StaffUser,
                      request: Request, db: Database) -> StaffAppointmentOut:
    """Mark a booked appointment as completed or no-show, once it has started."""
    now = current_time()
    marked = appointments.record_attendance(db, appointment_id, body.status, now, staff_user_id=user.id,
                                            info=request_info(request))
    db.commit()
    return StaffAppointmentOut.with_patient(marked, db.get(Patient, marked.patient_id), now)


class StaffCancellationTermsOut(BaseModel):
    appointment_id: str
    late: bool
    fee_usd: int
    notice_hours: int
    fee_waiver_reasons: list[str]


class StaffCancelRequest(BaseModel):
    waive_fee_reason: str | None = Field(default=None, description="One of fee_waiver_reasons, to waive a late fee.")


class StaffCancellationOut(BaseModel):
    appointment: StaffAppointmentOut
    late_fee_usd: int


def appointment_patient(db, appointment_id: str) -> str:
    found = db.get(Appointment, appointment_id)
    if found is None:
        raise AppointmentNotFound(f"There is no appointment {appointment_id}.")
    return found.patient_id


@router.get("/appointments/{appointment_id}/cancellation")
def cancellation_terms(appointment_id: AppointmentIdPath, user: StaffUser,
                       db: Database) -> StaffCancellationTermsOut:
    actor = actor_for_staff(user, appointment_patient(db, appointment_id))
    terms = appointments.cancellation_terms(db, actor, appointment_id, current_time())
    return StaffCancellationTermsOut(appointment_id=appointment_id, late=terms.late, fee_usd=terms.fee_usd,
                                     notice_hours=terms.notice_hours,
                                     fee_waiver_reasons=POLICIES["fee_waiver_reasons"])


@router.post("/appointments/{appointment_id}/cancel")
def cancel(appointment_id: AppointmentIdPath, body: StaffCancelRequest, user: StaffUser, request: Request,
           db: Database) -> StaffCancellationOut:
    now = current_time()
    actor = actor_for_staff(user, appointment_patient(db, appointment_id))
    cancellation = appointments.cancel_appointment(db, actor, appointment_id, now, info=request_info(request),
                                                   waive_fee_reason=body.waive_fee_reason)
    db.commit()
    patient = db.get(Patient, cancellation.appointment.patient_id)
    return StaffCancellationOut(appointment=StaffAppointmentOut.with_patient(cancellation.appointment, patient, now),
                                late_fee_usd=cancellation.fee_usd)


# ---------- Front-desk booking (on behalf of a patient) ----------

class StaffBookingRequest(BaseModel):
    patient_id: str = Field(pattern=r"^P-\d{4}$")
    doctor_id: str = Field(pattern=r"^dr-[a-z-]+$")
    appointment_type: str = Field(pattern=r"^[a-z_]+$", max_length=40)
    starts_at: StartTime
    mode: Literal["in_person", "telehealth"] = "in_person"


class StaffBookingOut(BaseModel):
    appointment: StaffAppointmentOut
    replaced_appointment: StaffAppointmentOut | None
    late_fee_usd: int


@router.post("/booking-proposals", status_code=status.HTTP_201_CREATED)
def propose_booking(body: StaffBookingRequest, user: StaffUser, db: Database) -> ProposalOut:
    existing_patient(db, body.patient_id)
    proposal = proposals.propose_booking(
        db, actor_for_staff(user, body.patient_id), patient_id=body.patient_id, doctor_id=body.doctor_id,
        appointment_type=body.appointment_type, starts_at=in_hospital_time(body.starts_at), mode=body.mode,
        now=current_time())
    db.commit()
    return ProposalOut(**describe_proposal(proposal))


@router.post("/appointments/{appointment_id}/reschedule-proposals", status_code=status.HTTP_201_CREATED)
def propose_reschedule(appointment_id: AppointmentIdPath, body: RescheduleRequest, user: StaffUser,
                       db: Database) -> ProposalOut:
    return reschedule_proposal(db, actor_for_staff(user, appointment_patient(db, appointment_id)), appointment_id, body)


@router.post("/booking-proposals/{proposal_id}/confirm")
def confirm_booking(proposal_id: Annotated[str, Path(pattern=r"^prop-[\w-]{10,40}$")], user: StaffUser,
                    request: Request, db: Database) -> StaffBookingOut:
    now = current_time()
    proposal = db.get(BookingProposal, proposal_id)
    patient_id = proposal.proposed_by_patient_id if proposal else "P-0000"  # unknown: reported as not found
    result = proposals.confirm_booking(db, actor_for_staff(user, patient_id), proposal_id, now,
                                       info=request_info(request))
    db.commit()
    patient = db.get(Patient, result.appointment.patient_id)
    return StaffBookingOut(
        appointment=StaffAppointmentOut.with_patient(result.appointment, patient, now),
        replaced_appointment=(StaffAppointmentOut.with_patient(result.replaced, patient, now)
                              if result.replaced else None),
        late_fee_usd=result.late_fee_usd)


# ---------- The day's schedule ----------

class ShiftOut(BaseModel):
    starts: str
    ends: str


class DoctorDayOut(BaseModel):
    doctor_id: str
    doctor_name: str
    department: str
    shifts: list[ShiftOut]
    appointments: list[StaffAppointmentOut]


@router.get("/schedule")
def schedule(_staff: StaffUser, db: Database, day: date | None = None,
             department_id: str | None = None) -> list[DoctorDayOut]:
    """Each doctor working that day (today if no day is given), with their shifts and booked appointments."""
    now = current_time()
    day = day or now.astimezone(HOSPITAL_TIME_ZONE).date()
    return [DoctorDayOut(
        doctor_id=entry["doctor"]["id"], doctor_name=entry["doctor"]["name"],
        department=describe_doctor(entry["doctor"])["department"],
        shifts=[ShiftOut(starts=f"{shift.starts:%H:%M}", ends=f"{shift.ends:%H:%M}") for shift in entry["shifts"]],
        appointments=[StaffAppointmentOut.with_patient(a, p, now) for a, p in entry["appointments"]],
    ) for entry in staff.day_schedule(db, day, department_id)]


# ---------- Patients ----------

class PatientRowOut(PatientSummary):
    phone: str
    email: str
    has_account: bool


class AccountOut(BaseModel):
    user_id: int
    email: str
    is_active: bool
    locked: bool
    last_login_at: datetime | None


class PatientDetailOut(PatientRowOut):
    age: int
    preferred_language: str
    insurance_plan: str | None
    insurance_member_id: str | None
    insurance_accepted: bool
    guardian_id: str | None
    dependents: list[PatientSummary]
    account: AccountOut | None
    upcoming: list[AppointmentOut]


@router.get("/patients")
def find_patients(_staff: StaffUser, db: Database, q: Annotated[str | None, Query(max_length=80)] = None,
                  limit: Annotated[int, Query(ge=1, le=100)] = 25,
                  offset: Annotated[int, Query(ge=0)] = 0) -> Page[PatientRowOut]:
    """Search by patient ID, name, or date of birth (YYYY-MM-DD)."""
    found, total = staff.search_patients(db, q, limit, offset)
    items = [PatientRowOut(patient_id=p.id, first_name=p.first_name, last_name=p.last_name,
                           date_of_birth=p.date_of_birth, phone=p.phone, email=p.email,
                           has_account=staff.account_of(db, p.id) is not None) for p in found]
    return Page[PatientRowOut](items=items, total=total, limit=limit, offset=offset)


@router.get("/patients/{patient_id}")
def patient_details(patient_id: PatientIdPath, _staff: StaffUser, db: Database) -> PatientDetailOut:
    now = current_time()
    patient = existing_patient(db, patient_id)
    account = staff.account_of(db, patient_id)
    children = db.query(Patient).filter(Patient.guardian_id == patient_id).order_by(Patient.date_of_birth).all()
    upcoming = db.query(Appointment).filter(Appointment.patient_id == patient_id, Appointment.status == "booked",
                                            Appointment.starts_at > now).order_by(Appointment.starts_at).all()
    return PatientDetailOut(
        patient_id=patient.id, first_name=patient.first_name, last_name=patient.last_name,
        date_of_birth=patient.date_of_birth, phone=patient.phone, email=patient.email,
        has_account=account is not None,
        age=age_on(patient.date_of_birth, now.astimezone(HOSPITAL_TIME_ZONE).date()),
        preferred_language=patient.preferred_language, insurance_plan=patient.insurance_plan,
        insurance_member_id=patient.insurance_member_id,
        insurance_accepted=patient.insurance_plan in ACCEPTED_INSURANCE, guardian_id=patient.guardian_id,
        dependents=[PatientSummary(patient_id=c.id, first_name=c.first_name, last_name=c.last_name,
                                   date_of_birth=c.date_of_birth) for c in children],
        account=AccountOut(user_id=account.id, email=account.email, is_active=account.is_active,
                           locked=bool(account.locked_until and account.locked_until > utc_now()),
                           last_login_at=account.last_login_at) if account else None,
        upcoming=[AppointmentOut.of(a, now) for a in upcoming],
    )
