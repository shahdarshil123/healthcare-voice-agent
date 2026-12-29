"""Public clinic information: departments, doctors, and free appointment times. No login needed.

The booking wizard uses these to show the choices. They reveal only the hospital's own information and FREE times,
never who is booked when.
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel

from app.api.deps import Database
from app.api.schemas import DepartmentOut, DoctorOut, TimeOut
from app.appointments import DoctorNotFound, find_next_available, get_doctor_availability
from app.availability_lookup import current_time
from app.clinic import CLINIC
from app.clinic_info import describe_department, describe_doctor, describe_time, search_doctors
from app.doctors import get_doctor

router = APIRouter(prefix="/api", tags=["clinic"])

DoctorIdPath = Annotated[str, Path(pattern=r"^dr-[a-z-]+$", description="From /api/doctors, e.g. dr-raj-patel.")]
AppointmentTypeQuery = Annotated[str, Query(pattern=r"^[a-z_]+$", max_length=40,
                                            description="An appointment type of the doctor's department.")]


class DoctorSearchOut(BaseModel):
    name_match: str | None  # resolved / ambiguous / possible / not_found (None when no name was given)
    doctors: list[DoctorOut]


class AvailabilityOut(BaseModel):
    doctor_id: str
    doctor_name: str
    appointment_type: str
    day: date | None  # None: the next free times over the coming two weeks
    free_slots: list[TimeOut]


@router.get("/departments")
def list_departments() -> list[DepartmentOut]:
    return [DepartmentOut(**describe_department(department)) for department in CLINIC["departments"]]


@router.get("/doctors")
def find_doctors(name: Annotated[str | None, Query(max_length=80)] = None,
                 department_id: Annotated[str | None, Query(max_length=60)] = None,
                 language: Annotated[str | None, Query(max_length=40)] = None) -> DoctorSearchOut:
    """Doctors by name (misspellings allowed), department and/or spoken language. No filters: every doctor."""
    doctors, name_match = search_doctors(name, department_id, language)
    return DoctorSearchOut(name_match=name_match, doctors=[DoctorOut(**describe_doctor(doctor)) for doctor in doctors])


@router.get("/doctors/{doctor_id}")
def doctor_details(doctor_id: DoctorIdPath) -> DoctorOut:
    doctor = get_doctor(doctor_id)
    if doctor is None:
        raise DoctorNotFound(f"There is no doctor with the ID {doctor_id!r}.")
    return DoctorOut(**describe_doctor(doctor))


@router.get("/doctors/{doctor_id}/availability")
def doctor_availability(doctor_id: DoctorIdPath, appointment_type: AppointmentTypeQuery, db: Database,
                        day: date | None = None) -> AvailabilityOut:
    """Free start times on one day (hospital date), or, without a day, the next free times."""
    now = current_time()
    if day is None:
        slots = find_next_available(db, doctor_id=doctor_id, appointment_type=appointment_type, now=now)
    else:
        slots = get_doctor_availability(db, doctor_id=doctor_id, appointment_type=appointment_type, day=day,
                                        now=now).slots
    return AvailabilityOut(doctor_id=doctor_id, doctor_name=get_doctor(doctor_id)["name"],
                           appointment_type=appointment_type, day=day,
                           free_slots=[TimeOut(**describe_time(slot)) for slot in slots])
