"""Tests for the patient API (app/api/patient.py) and the public clinic API (app/api/clinic.py).

They use the real API against the test database (the api_db fixture): every change is undone after each test.
"Now" is frozen at the seed data's reference moment, Tuesday 2026-10-20 12:00 hospital time.

Facts from the seed data (data/synthetic/) that these tests rely on:
- P-1001 has A-0001 (Dr. Elena Rivera, follow-up, Mon 2 Nov 10:00) and A-0006.
- P-1005 is the guardian of P-1004 (born 2019), who has A-0004.
- P-1008 had A-0008 on 13 Oct (completed). P-1010 already has 3 upcoming appointments (the maximum).
- P-1015 has A-0015 TOMORROW at 11:00 (less than 24 hours away: a late fee applies).
- P-1019 and P-1020 have no appointments.
"""

# Pytest passes fixtures in by parameter name, which Pylint misreads as unused or shadowed names.
# pylint: disable=redefined-outer-name,unused-argument

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import create_user
from app.main import app
from app.models import Appointment, AuditEvent, BookingProposal, Patient

PASSWORD = "a long enough password"


@pytest.fixture
def client(api_db, monkeypatch):
    monkeypatch.setenv("CAREVOICE_NOW", "2026-10-20T12:00")
    return TestClient(app)


def login_as(client, api_db, patient_id: str | None = None, role: str = "patient") -> dict:
    """Create an account (patient, or staff/admin when patient_id is None) and log in. Returns the auth header."""
    email = f"{(patient_id or role).lower()}@example.com"
    with api_db() as session:
        name = "Test User"
        if patient_id:
            patient = session.get(Patient, patient_id)
            name = f"{patient.first_name} {patient.last_name}"
        create_user(session, email=email, password=PASSWORD, full_name=name, role=role, patient_id=patient_id)
        session.commit()
    token = client.post("/api/auth/login", json={"email": email, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def free_slots(client, doctor_id="dr-raj-patel", appointment_type="follow_up", day="2026-10-26") -> list[str]:
    response = client.get(f"/api/doctors/{doctor_id}/availability",
                          params={"appointment_type": appointment_type, "day": day})
    return [slot["starts_at"] for slot in response.json()["free_slots"]]


def propose(client, headers, starts_at, **changes):
    body = {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up", "starts_at": starts_at, **changes}
    return client.post("/api/me/booking-proposals", json=body, headers=headers)


def confirm(client, headers, proposal_id):
    return client.post(f"/api/me/booking-proposals/{proposal_id}/confirm", headers=headers)


def reschedule(client, headers, appointment_id, starts_at):
    return client.post(f"/api/me/appointments/{appointment_id}/reschedule-proposals",
                       json={"starts_at": starts_at}, headers=headers)


def appointment(api_db, appointment_id) -> Appointment:
    with api_db() as session:
        return session.get(Appointment, appointment_id)


def audit_actions(api_db) -> list[str]:
    with api_db() as session:
        return list(session.scalars(select(AuditEvent.action).order_by(AuditEvent.id)))


# ---------- Public clinic information ----------

def test_departments_and_their_appointment_types_are_public(client):
    departments = client.get("/api/departments").json()
    assert len(departments) > 5 and all(department["appointment_types"] for department in departments)


def test_doctors_can_be_found_by_a_misspelled_name(client):
    result = client.get("/api/doctors", params={"name": "Dr. Raj Patell"}).json()
    assert result["doctors"][0]["doctor_id"] == "dr-raj-patel"


def test_an_unknown_doctor_is_a_404_in_the_standard_format(client):
    response = client.get("/api/doctors/dr-nobody-here")
    assert response.status_code == 404 and response.json()["error"]["code"] == "doctor_not_found"


def test_availability_for_a_day_and_the_next_free_times(client):
    assert free_slots(client)[0].startswith("2026-10-26T")
    upcoming = client.get("/api/doctors/dr-raj-patel/availability", params={"appointment_type": "follow_up"}).json()
    assert upcoming["day"] is None and 0 < len(upcoming["free_slots"]) <= 5


def test_availability_needs_a_type_the_department_offers(client):
    response = client.get("/api/doctors/dr-raj-patel/availability", params={"appointment_type": "mri"})
    assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_appointment_type"


# ---------- Who may use the patient API ----------

def test_the_patient_api_needs_a_patient_login(client, api_db):
    assert client.get("/api/me/profile").status_code == 401
    staff = login_as(client, api_db, role="staff")
    response = client.get("/api/me/profile", headers=staff)
    assert response.status_code == 403  # staff and admins get their own endpoints (Part D)


# ---------- Profile ----------

def test_a_patient_sees_their_own_profile(client, api_db):
    profile = client.get("/api/me/profile", headers=login_as(client, api_db, "P-1001")).json()
    assert profile["patient_id"] == "P-1001" and profile["date_of_birth"] == "1968-04-11"
    assert profile["insurance_plan"] == "Medicare" and profile["insurance_accepted"] is True


def test_contact_details_can_be_changed_and_the_change_is_audited(client, api_db):
    headers = login_as(client, api_db, "P-1001")
    response = client.patch("/api/me/profile", headers=headers,
                            json={"phone": "(503) 555-0199", "preferred_language": "Spanish"})

    assert response.status_code == 200
    assert response.json()["phone"] == "(503) 555-0199"
    with api_db() as session:
        event = session.scalars(select(AuditEvent).where(AuditEvent.action == "patient.update_profile")).one()
    assert event.details == {"fields": ["phone", "preferred_language"]}  # which fields, never their values


def test_name_and_date_of_birth_cant_be_changed_by_the_patient(client, api_db):
    response = client.patch("/api/me/profile", headers=login_as(client, api_db, "P-1001"),
                            json={"first_name": "Someone", "date_of_birth": "2000-01-01"})
    assert response.status_code == 422
    assert {field["field"] for field in response.json()["error"]["fields"]} == {"first_name", "date_of_birth"}


@pytest.mark.parametrize("changes", [{"phone": "(503) 867-5309"}, {"email": "daniel@gmail.com"}])
def test_only_fictional_contact_details_are_accepted(client, api_db, changes):
    response = client.patch("/api/me/profile", headers=login_as(client, api_db, "P-1001"), json=changes)
    assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_profile"


def test_insurance_must_be_a_plan_the_hospital_accepts(client, api_db):
    headers = login_as(client, api_db, "P-1001")
    refused = client.patch("/api/me/profile", headers=headers, json={"insurance_plan": "Made Up Health"})
    assert refused.status_code == 422

    self_pay = client.patch("/api/me/profile", headers=headers, json={"insurance_plan": None}).json()
    assert self_pay["insurance_plan"] is None and self_pay["insurance_member_id"] is None


def test_a_guardian_sees_their_children(client, api_db):
    children = client.get("/api/me/dependents", headers=login_as(client, api_db, "P-1005")).json()
    assert [(child["patient_id"], child["age"]) for child in children] == [("P-1004", 7)]


# ---------- Listing appointments ----------

def test_upcoming_appointments_are_listed_soonest_first_with_paging(client, api_db):
    headers = login_as(client, api_db, "P-1001")
    page = client.get("/api/me/appointments", params={"limit": 1}, headers=headers).json()
    assert page["total"] == 2 and [item["appointment_id"] for item in page["items"]] == ["A-0001"]
    assert page["items"][0]["can_change"] is True


def test_guardians_see_their_childs_appointments_too(client, api_db):
    page = client.get("/api/me/appointments", headers=login_as(client, api_db, "P-1005")).json()
    assert [item["appointment_id"] for item in page["items"]] == ["A-0004"]


def test_past_appointments(client, api_db):
    page = client.get("/api/me/appointments", params={"when": "past"},
                      headers=login_as(client, api_db, "P-1008")).json()
    assert [(item["appointment_id"], item["status"], item["can_change"]) for item in page["items"]] == [
        ("A-0008", "completed", False)]


def test_someone_elses_appointment_is_not_found(client, api_db):
    response = client.get("/api/me/appointments/A-0002", headers=login_as(client, api_db, "P-1001"))
    assert response.status_code == 404 and response.json()["error"]["code"] == "appointment_not_found"


# ---------- Booking: propose, then confirm ----------

def test_proposing_books_nothing_and_confirming_books_exactly_the_proposal(client, api_db):
    headers = login_as(client, api_db, "P-1019")
    starts_at = free_slots(client)[0]
    proposal = propose(client, headers, starts_at)

    assert proposal.status_code == 201
    assert "Raj Patel" in proposal.json()["summary"]
    assert client.get("/api/me/appointments", headers=headers).json()["total"] == 0  # nothing booked yet

    booked = confirm(client, headers, proposal.json()["proposal_id"])
    assert booked.status_code == 200
    assert booked.json()["appointment"]["starts_at"] == starts_at
    assert "appointment.create" in audit_actions(api_db)


def test_proposals_are_kept_in_the_database(client, api_db):
    # So a server restart between "here's the summary" and "yes" doesn't lose the booking.
    proposal_id = propose(client, login_as(client, api_db, "P-1019"), free_slots(client)[0]).json()["proposal_id"]
    with api_db() as session:
        assert session.get(BookingProposal, proposal_id) is not None


def test_confirming_twice_books_once(client, api_db):
    headers = login_as(client, api_db, "P-1019")
    proposal_id = propose(client, headers, free_slots(client)[0]).json()["proposal_id"]
    first, again = confirm(client, headers, proposal_id).json(), confirm(client, headers, proposal_id).json()
    assert first["appointment"]["appointment_id"] == again["appointment"]["appointment_id"]
    assert client.get("/api/me/appointments", headers=headers).json()["total"] == 1


def test_only_the_person_who_proposed_can_confirm(client, api_db):
    proposal_id = propose(client, login_as(client, api_db, "P-1019"), free_slots(client)[0]).json()["proposal_id"]
    response = confirm(client, login_as(client, api_db, "P-1020"), proposal_id)
    assert response.status_code == 404 and response.json()["error"]["code"] == "proposal_not_found"


def test_booking_rules_give_clear_errors(client, api_db):
    headers = login_as(client, api_db, "P-1019")
    assert propose(client, headers, "2026-10-26T09:10").json()["error"]["code"] == "invalid_time"
    taken = propose(client, headers, "2026-10-30T08:00")  # A-0005 is with Dr. Patel then
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "slot_unavailable"


def test_a_guardian_can_book_for_their_child_but_not_for_another_adult(client, api_db):
    headers = login_as(client, api_db, "P-1005")
    slot = free_slots(client, "dr-aisha-rahman")[0]
    child = propose(client, headers, slot, doctor_id="dr-aisha-rahman", patient_id="P-1004")
    assert child.status_code == 201 and child.json()["patient_id"] == "P-1004"

    adult = propose(client, headers, slot, doctor_id="dr-aisha-rahman", patient_id="P-1001")
    assert adult.status_code == 403 and adult.json()["error"]["code"] == "not_authorized"


# ---------- Rescheduling ----------

def test_rescheduling_moves_the_appointment_in_one_step(client, api_db):
    headers = login_as(client, api_db, "P-1001")
    new_time = free_slots(client, "dr-elena-rivera", day="2026-11-05")[0]
    proposal = reschedule(client, headers, "A-0001", new_time).json()
    assert proposal["replaces_appointment_id"] == "A-0001" and proposal["late_fee_usd"] == 0

    result = confirm(client, headers, proposal["proposal_id"]).json()
    assert result["appointment"]["starts_at"] == new_time
    assert result["appointment"]["rescheduled_from_id"] == "A-0001"
    assert result["replaced_appointment"]["status"] == "cancelled" and result["late_fee_usd"] == 0
    assert "appointment.reschedule" in audit_actions(api_db)


def test_a_late_reschedule_costs_the_late_cancellation_fee(client, api_db):
    # The clinic's policy (clinic.json): a late reschedule counts as a late cancellation.
    headers = login_as(client, api_db, "P-1015")
    proposal = reschedule(client, headers, "A-0015", free_slots(client, "dr-chidi-okafor", day="2026-10-28")[0]).json()
    assert proposal["late_fee_usd"] == 25 and "$25" in proposal["summary"]

    confirm(client, headers, proposal["proposal_id"])
    assert appointment(api_db, "A-0015").cancellation_fee_usd == 25


def test_rescheduling_works_even_at_the_booking_limit(client, api_db):
    headers = login_as(client, api_db, "P-1010")  # already has the maximum of 3 upcoming appointments
    assert propose(client, headers, free_slots(client)[0]).json()["error"]["code"] == "booking_limit_reached"

    new_time = free_slots(client, "dr-maya-chen", day="2026-11-11")[0]
    proposal = reschedule(client, headers, "A-0010", new_time)
    assert proposal.status_code == 201
    assert confirm(client, headers, proposal.json()["proposal_id"]).status_code == 200


def test_an_appointment_can_move_to_a_time_overlapping_its_old_one(client, api_db):
    # A-0001 is 10:00 on 2 Nov. Moving it 15 minutes later overlaps its own old time, which is fine.
    headers = login_as(client, api_db, "P-1001")
    proposal = reschedule(client, headers, "A-0001", "2026-11-02T10:15")
    assert proposal.status_code == 201
    assert confirm(client, headers, proposal.json()["proposal_id"]).status_code == 200


def test_if_the_new_time_is_taken_meanwhile_the_old_appointment_is_kept(client, api_db):
    headers = login_as(client, api_db, "P-1001")
    new_time = free_slots(client, "dr-elena-rivera", day="2026-11-05")[0]
    proposal_id = reschedule(client, headers, "A-0001", new_time).json()["proposal_id"]

    someone_else = login_as(client, api_db, "P-1020")  # takes that time first
    confirm(client, someone_else, propose(client, someone_else, new_time, doctor_id="dr-elena-rivera")
            .json()["proposal_id"])

    response = confirm(client, headers, proposal_id)
    assert response.status_code == 409
    assert appointment(api_db, "A-0001").status == "booked"  # all or nothing: the old one was NOT cancelled


def test_a_cancelled_appointment_cant_be_rescheduled(client, api_db):
    headers = login_as(client, api_db, "P-1001")
    client.post("/api/me/appointments/A-0001/cancel", headers=headers)
    response = reschedule(client, headers, "A-0001", free_slots(client, "dr-elena-rivera", day="2026-11-05")[0])
    assert response.status_code == 409 and response.json()["error"]["code"] == "invalid_transition"


# ---------- Cancelling ----------

def test_the_fee_is_shown_before_cancelling(client, api_db):
    free = client.get("/api/me/appointments/A-0001/cancellation", headers=login_as(client, api_db, "P-1001")).json()
    late = client.get("/api/me/appointments/A-0015/cancellation", headers=login_as(client, api_db, "P-1015")).json()
    assert (free["late"], free["fee_usd"]) == (False, 0)
    assert (late["late"], late["fee_usd"]) == (True, 25) and "$25" in late["message"]
    assert appointment(api_db, "A-0015").status == "booked"  # looking changes nothing


def test_cancelling_records_the_fee_and_can_only_happen_once(client, api_db):
    headers = login_as(client, api_db, "P-1015")
    response = client.post("/api/me/appointments/A-0015/cancel", headers=headers)

    assert response.json()["late_fee_usd"] == 25
    assert appointment(api_db, "A-0015").cancellation_fee_usd == 25
    assert "appointment.cancel" in audit_actions(api_db)
    again = client.post("/api/me/appointments/A-0015/cancel", headers=headers)
    assert again.status_code == 409


def test_nobody_can_cancel_someone_elses_appointment(client, api_db):
    response = client.post("/api/me/appointments/A-0001/cancel", headers=login_as(client, api_db, "P-1019"))
    assert response.status_code == 404
    assert appointment(api_db, "A-0001").status == "booked"
