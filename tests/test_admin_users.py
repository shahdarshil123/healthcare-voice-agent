"""Tests for admins managing accounts (app/api/admin.py and app/users.py): creating staff, searching, disabling
(which logs the person out at once), changing roles, unlocking, and the safety rules that stop an admin from
locking everyone out.
"""

# pylint: disable=redefined-outer-name,unused-argument

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import users
from app.auth import create_user
from app.errors import Conflict
from app.main import app
from app.models import AuditEvent, User

PASSWORD = "a long enough password"


@pytest.fixture
def client(api_db):
    return TestClient(app)


@pytest.fixture
def admin(client, login_as):
    return login_as(client, role="admin")


def new_staff(client, admin, email="nurse@example.com", role="staff"):
    return client.post("/api/admin/users", headers=admin, json={
        "email": email, "full_name": "Nora Nurse", "role": role, "password": PASSWORD})


def log_in(email) -> tuple[TestClient, dict]:
    """A separate browser (its own refresh cookie) logging in as this person."""
    browser = TestClient(app)
    response = browser.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.json()
    return browser, {"Authorization": f"Bearer {response.json()['access_token']}"}


def my_id(client, headers) -> int:
    return client.get("/api/auth/me", headers=headers).json()["id"]


# ---------- Creating and finding accounts ----------

def test_an_admin_creates_a_staff_account_who_can_then_log_in(client, admin, api_db):
    response = new_staff(client, admin)

    assert response.status_code == 201
    created = response.json()
    assert created["role"] == "staff"
    assert created["is_active"] is True
    assert created["patient_id"] is None
    _, nurse = log_in("nurse@example.com")
    assert client.get("/api/staff/dashboard", headers=nurse).status_code == 200
    with api_db() as session:
        event = session.scalars(select(AuditEvent).where(AuditEvent.action == "user.create",
                                                          AuditEvent.target_id == str(created["id"]))).one()
        assert event.actor_user_id == my_id(client, admin)


def test_an_email_can_only_be_used_once(client, admin):
    new_staff(client, admin)
    response = new_staff(client, admin, email="NURSE@example.com")
    assert response.status_code == 409


def test_staff_accounts_need_a_long_password_and_a_staff_role(client, admin):
    short = client.post("/api/admin/users", headers=admin, json={
        "email": "x@example.com", "full_name": "X Y", "role": "staff", "password": "short"})
    assert short.status_code == 422

    patient = client.post("/api/admin/users", headers=admin, json={
        "email": "x@example.com", "full_name": "X Y", "role": "patient", "password": PASSWORD})
    assert patient.status_code == 422  # patients sign up themselves, linked to their record


def test_accounts_can_be_searched_and_filtered(client, admin, login_as):
    new_staff(client, admin)
    login_as(client, "P-1001")

    everyone = client.get("/api/admin/users", headers=admin).json()
    assert everyone["total"] == 3

    staff_only = client.get("/api/admin/users", params={"role": "staff"}, headers=admin).json()
    assert [user["email"] for user in staff_only["items"]] == ["nurse@example.com"]

    by_patient = client.get("/api/admin/users", params={"q": "p-1001"}, headers=admin).json()
    assert [user["patient_id"] for user in by_patient["items"]] == ["P-1001"]


# ---------- Disabling and enabling ----------

def test_disabling_an_account_logs_it_out_at_once(client, admin):
    nurse_id = new_staff(client, admin).json()["id"]
    browser, nurse = log_in("nurse@example.com")

    response = client.patch(f"/api/admin/users/{nurse_id}", json={"is_active": False}, headers=admin)

    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert browser.get("/api/staff/dashboard", headers=nurse).status_code == 401  # the old access token
    assert browser.post("/api/auth/refresh").status_code == 401  # and the refresh cookie
    login = browser.post("/api/auth/login", json={"email": "nurse@example.com", "password": PASSWORD})
    assert login.status_code == 403  # the right password, but the account is disabled


def test_a_disabled_account_can_be_enabled_again(client, admin):
    nurse_id = new_staff(client, admin).json()["id"]
    client.patch(f"/api/admin/users/{nurse_id}", json={"is_active": False}, headers=admin)

    client.patch(f"/api/admin/users/{nurse_id}", json={"is_active": True}, headers=admin)

    log_in("nurse@example.com")


def test_admins_cannot_disable_or_demote_themselves(client, admin):
    me = my_id(client, admin)

    disable = client.patch(f"/api/admin/users/{me}", json={"is_active": False}, headers=admin)
    demote = client.patch(f"/api/admin/users/{me}", json={"role": "staff"}, headers=admin)

    for response in (disable, demote):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "not_allowed_on_self"


def test_the_last_active_admin_is_protected(api_db):
    """Through the API this can't happen (the admin asking is an active admin, and can't change themselves), so
    the rule is checked directly: it guards against two admins demoting each other at the same moment."""
    with api_db() as session:
        only_admin = create_user(session, email="boss@example.com", password=PASSWORD, full_name="Boss",
                                 role="admin")
        someone = create_user(session, email="staff@example.com", password=PASSWORD, full_name="Staff",
                              role="staff")
        with pytest.raises(Conflict):
            users.update_user(session, someone, only_admin.id, is_active=False)
        with pytest.raises(Conflict):
            users.update_user(session, someone, only_admin.id, role="staff")


# ---------- Roles ----------

def test_staff_can_be_made_admin_and_their_old_tokens_stop_working(client, admin):
    nurse_id = new_staff(client, admin).json()["id"]
    browser, nurse = log_in("nurse@example.com")

    response = client.patch(f"/api/admin/users/{nurse_id}", json={"role": "admin"}, headers=admin)

    assert response.json()["role"] == "admin"
    assert browser.get("/api/staff/dashboard", headers=nurse).status_code == 401  # the token said "staff"
    _, promoted = log_in("nurse@example.com")
    assert client.get("/api/admin/users", headers=promoted).status_code == 200


def test_a_patient_account_stays_a_patient_account(client, admin, login_as):
    login_as(client, "P-1001")
    patient_id = client.get("/api/admin/users", params={"role": "patient"}, headers=admin).json()["items"][0]["id"]

    response = client.patch(f"/api/admin/users/{patient_id}", json={"role": "staff"}, headers=admin)

    assert response.status_code == 409


def test_an_unknown_user_is_a_404(client, admin):
    response = client.patch("/api/admin/users/999999", json={"is_active": False}, headers=admin)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "user_not_found"


def test_a_name_change_is_audited_without_the_names(client, admin, api_db):
    nurse_id = new_staff(client, admin).json()["id"]

    client.patch(f"/api/admin/users/{nurse_id}", json={"full_name": "Nora Smith"}, headers=admin)

    with api_db() as session:
        assert session.get(User, nurse_id).full_name == "Nora Smith"
        event = session.scalars(select(AuditEvent).where(AuditEvent.action == "user.update")).one()
        assert event.details == {"full_name": True}


# ---------- Unlocking ----------

def test_an_admin_can_end_a_lockout_early(client, admin):
    nurse_id = new_staff(client, admin).json()["id"]
    browser = TestClient(app)
    for _ in range(5):
        browser.post("/api/auth/login", json={"email": "nurse@example.com", "password": "wrong password!!"})
    locked = browser.post("/api/auth/login", json={"email": "nurse@example.com", "password": PASSWORD})
    assert locked.status_code == 423
    listed = client.get("/api/admin/users", params={"q": "nurse"}, headers=admin).json()["items"][0]
    assert listed["locked"] is True

    response = client.post(f"/api/admin/users/{nurse_id}/unlock", headers=admin)

    assert response.status_code == 200
    assert response.json()["locked"] is False
    log_in("nurse@example.com")
