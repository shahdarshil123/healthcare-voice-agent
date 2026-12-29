"""Tests for accounts, logins and roles (app/auth.py, app/api/auth.py, app/api/deps.py, app/api/admin.py).

They use the real API against the test database (see the api_db fixture in conftest.py): every change is undone
after each test. P-1001 is a fictional patient born 1968-04-11 (data/synthetic/patients.json).
"""

# Pytest passes fixtures in by parameter name, which Pylint misreads as unused or shadowed names.
# pylint: disable=redefined-outer-name,unused-argument

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app import auth
from app.auth import create_user
from app.main import app
from app.models import AuditEvent, Patient, User
from app.security import utc_now

PASSWORD = "a long enough password"
ADMIN_PASSWORD = "the admin's long password"


@pytest.fixture
def client(api_db):
    return TestClient(app)


def register(client, email="pat@example.com", patient_id="P-1001", date_of_birth="1968-04-11", password=PASSWORD):
    return client.post("/api/auth/register", json={"email": email, "password": password,
                                                   "patient_id": patient_id, "date_of_birth": date_of_birth})


def login(client, email="pat@example.com", password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def bearer(response) -> dict:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def make_account(api_db, role: str, email: str, password: str = ADMIN_PASSWORD) -> None:
    with api_db() as session:
        create_user(session, email=email, password=password, full_name=f"Test {role}", role=role)
        session.commit()


def audit_actions(api_db) -> list[tuple[str, str]]:
    with api_db() as session:
        return [(event.action, event.outcome) for event in session.scalars(select(AuditEvent).order_by(AuditEvent.id))]


# ---------- Registering (patient self sign-up) ----------

def test_a_patient_can_register_and_is_logged_in(client, api_db):
    response = register(client)

    assert response.status_code == 201
    user = response.json()["user"]
    assert user["role"] == "patient" and user["patient_id"] == "P-1001"
    with api_db() as session:
        patient = session.get(Patient, "P-1001")
    assert user["full_name"] == f"{patient.first_name} {patient.last_name}"  # taken from the record, not typed
    assert response.cookies.get("carevoice_refresh")
    assert "httponly" in response.headers["set-cookie"].lower()
    assert ("auth.register", "success") in audit_actions(api_db)


def test_registering_needs_the_right_date_of_birth(client, api_db):
    response = register(client, date_of_birth="1968-04-12")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "patient_not_verified"
    assert ("auth.register", "failure") in audit_actions(api_db)


def test_a_patient_can_only_have_one_account(client):
    register(client)
    assert register(client, email="someone.else@example.com").status_code == 409


def test_an_email_can_only_be_used_once_whatever_its_capitals(client, api_db):
    register(client, email="Pat@Example.com")
    with api_db() as session:
        other = session.scalars(select(Patient).where(Patient.id != "P-1001", Patient.guardian_id.is_(None))).first()
    response = register(client, email="pat@example.COM", patient_id=other.id,
                        date_of_birth=other.date_of_birth.isoformat())
    assert response.status_code == 409
    with api_db() as session:
        assert session.scalars(select(User.email)).all() == ["pat@example.com"]  # stored in lowercase


@pytest.mark.parametrize("password", ["short", "x" * 129])
def test_a_password_must_have_a_sensible_length(client, password):
    response = register(client, password=password)
    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["field"] == "password"


def test_the_password_cant_be_the_email(client):
    response = register(client, email="patient.one@example.com", password="patient.one@example.com")
    assert response.json()["error"]["code"] == "weak_password"


def test_the_password_is_never_stored_or_returned(client, api_db):
    response = register(client)
    with api_db() as session:
        stored = session.scalars(select(User.password_hash)).one()
    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    assert PASSWORD not in response.text and "argon2" not in response.text


# ---------- Logging in ----------

def test_login_returns_a_token_that_works(client, api_db):
    register(client)
    response = login(client)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    me = client.get("/api/auth/me", headers=bearer(response))
    assert me.json()["email"] == "pat@example.com"
    assert ("auth.login", "success") in audit_actions(api_db)


def test_a_wrong_password_and_an_unknown_email_look_the_same(client):
    register(client)
    wrong_password = login(client, password="not the right password")
    unknown_email = login(client, email="nobody@example.com")

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json()["error"]["message"] == unknown_email.json()["error"]["message"]


def test_the_account_locks_after_5_wrong_passwords(client, api_db):
    register(client)
    for _ in range(5):
        login(client, password="not the right password")

    locked = login(client)  # even the RIGHT password is refused while locked
    assert locked.status_code == 423
    assert locked.json()["error"]["code"] == "account_locked"
    assert ("auth.account_locked", "success") in audit_actions(api_db)


def test_the_lock_ends_after_15_minutes(client, monkeypatch):
    register(client)
    for _ in range(5):
        login(client, password="not the right password")

    later = utc_now() + timedelta(minutes=16)
    monkeypatch.setattr(auth, "utc_now", lambda: later)
    assert login(client).status_code == 200


def test_a_successful_login_resets_the_count(client):
    register(client)
    for _ in range(4):
        login(client, password="not the right password")
    login(client)
    for _ in range(4):
        login(client, password="not the right password")
    assert login(client).status_code == 200  # 4 + 4 failures, but never 5 in a row


def test_a_disabled_account_cant_log_in(client, api_db):
    register(client)
    with api_db() as session:
        session.scalars(select(User)).one().is_active = False
        session.commit()
    assert login(client).status_code == 403


def test_too_many_login_attempts_from_one_computer_are_slowed_down(client):
    responses = [login(client, email=f"guess{n}@example.com") for n in range(11)]
    assert responses[-1].status_code == 429
    assert int(responses[-1].headers["Retry-After"]) > 0


# ---------- Using the access token ----------

def test_protected_endpoints_need_a_token(client):
    response = client.get("/api/auth/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_a_garbage_token_is_refused(client):
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer nonsense"}).status_code == 401


def test_disabling_an_account_ends_its_sessions_at_once(client, api_db):
    headers = bearer(register(client))
    with api_db() as session:
        session.scalars(select(User)).one().is_active = False
        session.commit()
    assert client.get("/api/auth/me", headers=headers).status_code == 401


# ---------- Refreshing and logging out ----------

def test_refresh_gives_a_new_access_token_and_rotates_the_cookie(client):
    first_cookie = register(client).cookies["carevoice_refresh"]
    response = client.post("/api/auth/refresh")

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert response.cookies["carevoice_refresh"] != first_cookie


def test_reusing_an_old_refresh_token_logs_out_the_whole_family(client, api_db):
    stolen = register(client).cookies["carevoice_refresh"]
    client.post("/api/auth/refresh")  # the real user refreshes: "stolen" is now an old, revoked token

    attacker = TestClient(app, cookies={"carevoice_refresh": stolen})
    assert attacker.post("/api/auth/refresh").status_code == 401
    assert client.post("/api/auth/refresh").status_code == 401  # the real user's newer token was revoked too
    assert ("auth.refresh_token_reused", "failure") in audit_actions(api_db)


def test_refresh_without_a_cookie_is_refused(client):
    response = client.post("/api/auth/refresh")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_refresh_token"


def test_after_logout_the_refresh_cookie_no_longer_works(client):
    cookie = register(client).cookies["carevoice_refresh"]
    assert client.post("/api/auth/logout").status_code == 204

    assert TestClient(app, cookies={"carevoice_refresh": cookie}).post("/api/auth/refresh").status_code == 401


# ---------- Changing the password ----------

def test_changing_the_password_logs_out_every_other_session(client):
    register(client)
    other_device = TestClient(app)
    other_headers = bearer(login(other_device))

    response = client.post("/api/auth/change-password", headers=bearer(login(client)),
                           json={"current_password": PASSWORD, "new_password": "a brand new long password"})

    assert response.status_code == 200
    assert client.get("/api/auth/me", headers=bearer(response)).status_code == 200  # this device: still in
    assert other_device.get("/api/auth/me", headers=other_headers).status_code == 401  # old access token
    assert other_device.post("/api/auth/refresh").status_code == 401  # old refresh token
    assert login(client, password="a brand new long password").status_code == 200


def test_changing_the_password_needs_the_current_one(client):
    headers = bearer(register(client))
    response = client.post("/api/auth/change-password", headers=headers,
                           json={"current_password": "a wrong guess!!", "new_password": "a brand new long password"})
    assert response.status_code == 400


# ---------- Roles (RBAC) ----------

def test_only_admins_can_read_the_audit_log(client, api_db):
    patient = bearer(register(client))
    make_account(api_db, "staff", "staff@example.com")
    make_account(api_db, "admin", "admin@example.com")
    staff, admin = bearer(login(client, "staff@example.com", ADMIN_PASSWORD)), bearer(
        login(client, "admin@example.com", ADMIN_PASSWORD))

    assert client.get("/api/admin/audit-log").status_code == 401
    assert client.get("/api/admin/audit-log", headers=patient).status_code == 403
    assert client.get("/api/admin/audit-log", headers=staff).status_code == 403
    page = client.get("/api/admin/audit-log", headers=admin).json()
    assert page["total"] >= 4 and page["items"][0]["action"] == "auth.login"  # newest first


def test_the_audit_log_can_be_filtered(client, api_db):
    register(client)
    login(client, password="not the right password")
    make_account(api_db, "admin", "admin@example.com")
    admin = bearer(login(client, "admin@example.com", ADMIN_PASSWORD))

    page = client.get("/api/admin/audit-log", params={"action": "auth.login", "outcome": "failure"},
                      headers=admin).json()
    assert page["total"] == 1 and page["items"][0]["details"] == {"reason": "wrong_password"}


def test_staff_and_admins_cant_be_created_through_sign_up(client):
    # Registration always makes a PATIENT account: the request has no way to ask for another role.
    response = client.post("/api/auth/register", json={
        "email": "sneaky@example.com", "password": PASSWORD, "patient_id": "P-1001",
        "date_of_birth": "1968-04-11", "role": "admin"})
    assert response.json()["user"]["role"] == "patient"


def test_the_database_requires_patient_accounts_to_be_linked(api_db):
    with api_db() as session, pytest.raises(DBAPIError, match="only_patients_are_linked"):
        session.add(User(email="x@example.com", password_hash="x", full_name="X", role="patient"))
        session.flush()


# ---------- The audit log is append-only ----------

def test_the_audit_log_cant_be_changed_or_deleted(client, api_db):
    register(client)
    for statement in ("UPDATE audit_log SET outcome = 'failure'", "DELETE FROM audit_log"):
        with api_db() as session, pytest.raises(DBAPIError, match="append-only"):
            session.execute(text(statement))
