"""Tests for the staff API (app/api/staff.py): who may use it, the dashboard, appointments, attendance, the fee
waiver, front-desk booking, the day's schedule, and patient search.

Same set-up as test_patient_api.py: the real API on the test database (undone after each test), with "now" frozen
at Tuesday 2026-10-20 12:00 hospital time. Seed facts used here:
- A-0015 (P-1015, Dr. Chidi Okafor, dermatology) is TOMORROW, Wed 21 Oct, at 11:00: within 24 hours, so late.
- In the last 30 days: A-0008 was completed (13 Oct) and A-0013 was a no-show (19 Oct). Nothing is booked today.
- P-1010 has 3 upcoming appointments (the maximum). P-1005 is the guardian of P-1004. P-1019 has none.
"""

# pylint: disable=redefined-outer-name,unused-argument

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import Appointment, AuditEvent, Patient


@pytest.fixture
def client(api_db, monkeypatch):
    monkeypatch.setenv("CAREVOICE_NOW", "2026-10-20T12:00")
    return TestClient(app)


@pytest.fixture
def staff(client, login_as):
    return login_as(client, role="staff")


def appointment(api_db, appointment_id) -> Appointment:
    with api_db() as session:
        return session.get(Appointment, appointment_id)


def audit_rows(api_db, action) -> list[AuditEvent]:
    with api_db() as session:
        return list(session.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def free_slots(client, doctor_id="dr-raj-patel", appointment_type="follow_up", day="2026-10-26") -> list[str]:
    response = client.get(f"/api/doctors/{doctor_id}/availability",
                          params={"appointment_type": appointment_type, "day": day})
    return [slot["starts_at"] for slot in response.json()["free_slots"]]


# ---------- Who may use it ----------

def test_staff_endpoints_need_a_staff_or_admin_account(client, login_as):
    assert client.get("/api/staff/dashboard").status_code == 401  # not logged in

    patient = login_as(client, "P-1001")
    response = client.get("/api/staff/dashboard", headers=patient)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"

    assert client.get("/api/staff/dashboard", headers=login_as(client, role="staff")).status_code == 200
    assert client.get("/api/staff/dashboard", headers=login_as(client, role="admin")).status_code == 200


def test_staff_cannot_use_admin_endpoints(client, staff):
    assert client.get("/api/admin/users", headers=staff).status_code == 403
    assert client.get("/api/admin/audit-log", headers=staff).status_code == 403


# ---------- Dashboard ----------

def test_the_dashboard_counts_the_seed_data(client, staff, api_db):
    board = client.get("/api/staff/dashboard", headers=staff).json()

    assert board["today"] == "2026-10-20"
    assert board["today_by_status"] == {}
    assert board["upcoming_7_days"] == 1  # A-0015 tomorrow
    assert board["last_30_days"]["completed"] == 1
    assert board["last_30_days"]["no_show"] == 1
    assert board["last_30_days"]["no_show_rate"] == 0.5
    assert [day["day"] for day in board["next_14_days"]][:2] == ["2026-10-20", "2026-10-21"]
    assert len(board["next_14_days"]) == 14
    assert board["next_14_days"][1]["booked"] == 1
    with api_db() as session:
        assert board["patients"] == session.query(Patient).count()
    assert board["active_accounts"]["staff"] == 1
    departments = {row["department_id"]: row["booked"] for row in board["next_30_days_by_department"]}
    assert departments["dermatology"] == 2  # A-0002 and A-0015


def test_a_late_cancellation_shows_up_in_the_dashboard_fees(client, staff):
    before = client.get("/api/staff/dashboard", headers=staff).json()["last_30_days"]
    client.post("/api/staff/appointments/A-0015/cancel", json={}, headers=staff)
    after = client.get("/api/staff/dashboard", headers=staff).json()["last_30_days"]

    assert after["cancelled"] == before["cancelled"] + 1
    assert after["late_fees_usd"] == before["late_fees_usd"] + 25


# ---------- Appointments ----------

def test_appointments_can_be_filtered_by_day(client, staff):
    page = client.get("/api/staff/appointments", params={"day_from": "2026-10-21", "day_to": "2026-10-21"},
                      headers=staff).json()

    assert page["total"] == 1
    found = page["items"][0]
    assert found["appointment_id"] == "A-0015"
    assert found["patient_id"] == "P-1015"
    assert found["patient_name"]


def test_appointments_can_be_filtered_by_patient_doctor_and_status(client, staff):
    by_patient = client.get("/api/staff/appointments", params={"patient_id": "P-1010"}, headers=staff).json()
    assert by_patient["total"] == 3
    starts = [item["starts_at"] for item in by_patient["items"]]
    assert starts == sorted(starts)  # soonest first

    by_doctor = client.get("/api/staff/appointments", params={"doctor_id": "dr-maya-chen"}, headers=staff).json()
    assert {item["doctor_id"] for item in by_doctor["items"]} == {"dr-maya-chen"}

    missed = client.get("/api/staff/appointments", params={"status": "no_show"}, headers=staff).json()
    assert [item["patient_id"] for item in missed["items"]] == ["P-1011"]


def test_an_unknown_appointment_is_a_404(client, staff):
    response = client.get("/api/staff/appointments/A-9999", headers=staff)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "appointment_not_found"


# ---------- Attendance ----------

def test_attendance_can_only_be_recorded_once_the_appointment_has_started(client, staff):
    response = client.post("/api/staff/appointments/A-0015/attendance", json={"status": "completed"}, headers=staff)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_transition"


def test_staff_mark_an_appointment_as_completed(client, staff, api_db, monkeypatch):
    monkeypatch.setenv("CAREVOICE_NOW", "2026-10-21T12:00")  # A-0015 started an hour ago

    response = client.post("/api/staff/appointments/A-0015/attendance", json={"status": "completed"}, headers=staff)

    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert appointment(api_db, "A-0015").status == "completed"
    [event] = audit_rows(api_db, "appointment.completed")
    assert event.target_id == "A-0015"

    again = client.post("/api/staff/appointments/A-0015/attendance", json={"status": "no_show"}, headers=staff)
    assert again.status_code == 409  # it is not booked any more


def test_attendance_must_be_completed_or_no_show(client, staff):
    response = client.post("/api/staff/appointments/A-0015/attendance", json={"status": "cancelled"}, headers=staff)
    assert response.status_code == 422


# ---------- Cancelling, and waiving the late fee ----------

def test_staff_see_the_fee_and_the_reasons_it_can_be_waived(client, staff):
    terms = client.get("/api/staff/appointments/A-0015/cancellation", headers=staff).json()

    assert terms["late"] is True
    assert terms["fee_usd"] == 25
    assert "medical emergency" in terms["fee_waiver_reasons"]


def test_a_late_cancellation_by_staff_charges_the_fee_by_default(client, staff, api_db):
    response = client.post("/api/staff/appointments/A-0015/cancel", json={}, headers=staff)

    assert response.status_code == 200
    assert response.json()["late_fee_usd"] == 25
    assert appointment(api_db, "A-0015").cancellation_fee_usd == 25


def test_staff_can_waive_the_fee_for_a_listed_reason(client, staff, api_db):
    response = client.post("/api/staff/appointments/A-0015/cancel", json={"waive_fee_reason": "medical emergency"},
                           headers=staff)

    assert response.status_code == 200
    assert response.json()["late_fee_usd"] == 0
    assert appointment(api_db, "A-0015").cancellation_fee_usd == 0
    [event] = audit_rows(api_db, "appointment.cancel")
    assert event.details["fee_waived"] == "medical emergency"


def test_a_fee_cannot_be_waived_for_any_other_reason(client, staff, api_db):
    response = client.post("/api/staff/appointments/A-0015/cancel", json={"waive_fee_reason": "overslept"},
                           headers=staff)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "fee_waiver_not_allowed"
    assert appointment(api_db, "A-0015").status == "booked"


def test_patients_cannot_waive_their_own_fee(client, api_db):
    from app.appointments import FeeWaiverNotAllowed, actor_for_user, cancel_appointment  # pylint: disable=import-outside-toplevel
    from app.auth import create_user  # pylint: disable=import-outside-toplevel
    from app.availability_lookup import current_time  # pylint: disable=import-outside-toplevel

    with api_db() as session:
        user = create_user(session, email="p1015@example.com", password="a long enough password",
                           full_name="Test", role="patient", patient_id="P-1015")
        with pytest.raises(FeeWaiverNotAllowed):
            cancel_appointment(session, actor_for_user(user), "A-0015", current_time(),
                               waive_fee_reason="medical emergency")


# ---------- Front-desk booking ----------

def test_staff_book_for_a_patient_in_two_steps(client, staff, api_db):
    starts_at = free_slots(client)[0]

    proposal = client.post("/api/staff/booking-proposals", headers=staff, json={
        "patient_id": "P-1019", "doctor_id": "dr-raj-patel", "appointment_type": "follow_up",
        "starts_at": starts_at})
    assert proposal.status_code == 201
    confirmed = client.post(f"/api/staff/booking-proposals/{proposal.json()['proposal_id']}/confirm", headers=staff)

    assert confirmed.status_code == 200
    booked = confirmed.json()["appointment"]
    assert booked["patient_id"] == "P-1019"
    assert booked["patient_name"]
    [event] = audit_rows(api_db, "appointment.create")
    staff_user_id = client.get("/api/auth/me", headers=staff).json()["id"]
    assert event.actor_user_id == staff_user_id  # the log says WHICH staff member booked it


def test_front_desk_booking_follows_the_patient_rules(client, staff):
    starts_at = free_slots(client)[0]
    body = {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up", "starts_at": starts_at}

    too_many = client.post("/api/staff/booking-proposals", json={"patient_id": "P-1010", **body}, headers=staff)
    assert too_many.status_code == 409
    assert too_many.json()["error"]["code"] == "booking_limit_reached"

    unknown = client.post("/api/staff/booking-proposals", json={"patient_id": "P-9999", **body}, headers=staff)
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "patient_not_found"


def test_staff_reschedule_for_a_patient(client, staff, api_db):
    new_time = free_slots(client, "dr-elena-rivera", "follow_up", "2026-11-05")[0]

    proposal = client.post("/api/staff/appointments/A-0001/reschedule-proposals", json={"starts_at": new_time},
                           headers=staff)
    assert proposal.status_code == 201
    confirmed = client.post(f"/api/staff/booking-proposals/{proposal.json()['proposal_id']}/confirm",
                            headers=staff).json()

    assert confirmed["replaced_appointment"]["appointment_id"] == "A-0001"
    assert confirmed["late_fee_usd"] == 0  # more than 24 hours ahead
    assert appointment(api_db, "A-0001").status == "cancelled"
    assert appointment(api_db, confirmed["appointment"]["appointment_id"]).rescheduled_from_id == "A-0001"


def test_confirming_an_unknown_proposal_is_a_404(client, staff):
    response = client.post("/api/staff/booking-proposals/prop-does-not-exist/confirm", headers=staff)
    assert response.status_code == 404


# ---------- The day's schedule ----------

def test_the_schedule_lists_each_working_doctor_with_their_appointments(client, staff):
    day = client.get("/api/staff/schedule", params={"day": "2026-10-21"}, headers=staff).json()  # a Wednesday

    by_doctor = {entry["doctor_id"]: entry for entry in day}
    assert by_doctor["dr-chidi-okafor"]["shifts"]
    assert [a["appointment_id"] for a in by_doctor["dr-chidi-okafor"]["appointments"]] == ["A-0015"]
    assert "dr-elena-rivera" not in by_doctor  # she works Mondays and Thursdays


def test_the_schedule_can_show_one_department(client, staff):
    day = client.get("/api/staff/schedule", params={"day": "2026-10-21", "department_id": "dermatology"},
                     headers=staff).json()
    assert day
    assert {entry["department"] for entry in day} == {"Dermatology"}


# ---------- Patients ----------

def test_patients_can_be_found_by_id_or_name(client, staff, api_db):
    by_id = client.get("/api/staff/patients", params={"q": "P-1005"}, headers=staff).json()
    assert [row["patient_id"] for row in by_id["items"]] == ["P-1005"]

    with api_db() as session:
        last_name = session.get(Patient, "P-1005").last_name
    by_name = client.get("/api/staff/patients", params={"q": last_name.lower()}, headers=staff).json()
    assert "P-1005" in [row["patient_id"] for row in by_name["items"]]


def test_a_patient_record_shows_dependents_account_and_upcoming_visits(client, staff, login_as):
    record = client.get("/api/staff/patients/P-1005", headers=staff).json()
    assert [child["patient_id"] for child in record["dependents"]] == ["P-1004"]
    assert record["account"] is None
    assert record["has_account"] is False

    login_as(client, "P-1001")
    record = client.get("/api/staff/patients/P-1001", headers=staff).json()
    assert record["account"]["email"] == "p-1001@example.com"
    assert record["account"]["locked"] is False
    assert [a["appointment_id"] for a in record["upcoming"]] == ["A-0001", "A-0006"]


def test_an_unknown_patient_is_a_404(client, staff):
    response = client.get("/api/staff/patients/P-9999", headers=staff)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "patient_not_found"
