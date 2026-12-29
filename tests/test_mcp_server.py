"""Integration tests for the MCP tools (app/mcp_server.py), called the way an agent will call them.

Every call goes through a real MCP client, over the MCP HTTP protocol, with the session token in the
Authorization header. The HTTP requests are handed straight to the app in memory (no network or port), and the
tools use the test database (see conftest.py), so every test's changes are undone afterwards.
Needs PostgreSQL: docker compose up -d
"""

# pylint: disable=redefined-outer-name,unused-argument

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import main, mcp_server, proposals
from app.models import Appointment, AuditEvent, Patient, User
from app.security import create_access_token, utc_now

LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 10, 20, 12, 0, tzinfo=LA)  # the seed data's reference moment (a Tuesday, noon)
URL = "http://127.0.0.1:8010/mcp"


@pytest.fixture
def tool_db(db_engine, monkeypatch):
    """Point the tools at the test database, inside a transaction undone after the test."""
    connection = db_engine.connect()
    transaction = connection.begin()
    # The tools commit their writes; here a "commit" only ends a savepoint, so the rollback below undoes it all.
    factory = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
    monkeypatch.setattr(mcp_server, "database", factory)
    monkeypatch.setattr(proposals, "_proposals", {})
    monkeypatch.setenv("CAREVOICE_NOW", NOW.replace(tzinfo=None).isoformat())
    yield factory
    transaction.rollback()
    connection.close()


def account_for(tool_db, patient_id: str, role: str = "patient") -> User:
    """The login account of a fictional patient (created the first time). Logging in itself is tested in
    test_auth.py; here we only need a valid account to make tokens for."""
    with tool_db(expire_on_commit=False) as session:  # keep the values readable after the session closes
        user = session.scalars(select(User).where(User.patient_id == patient_id)).one_or_none()
        if user is None:
            patient = session.get(Patient, patient_id)
            user = User(email=f"{patient_id.lower()}@example.com", password_hash="not-used-here",
                        full_name=f"{patient.first_name} {patient.last_name}", role=role, patient_id=patient_id,
                        is_active=True, token_version=0, failed_login_attempts=0)
            session.add(user)
            session.commit()
        return user


def token_for(tool_db, account_patient_id: str, **token_changes) -> str:
    """An access token for a patient's account, exactly as /api/auth/login would issue it."""
    user = account_for(tool_db, account_patient_id)
    claims = {"user_id": user.id, "role": user.role, "patient_id": user.patient_id,
              "token_version": user.token_version, **token_changes}
    return create_access_token(**claims)


async def call_async(tool: str, arguments: dict, token: str | None):
    # A fresh copy of the MCP web app per call: its request handling can only be started once.
    app = mcp_server.server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True,
                                                json_response=True)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8010", headers=headers) as http:
        async with Client(streamable_http_client(URL, http_client=http)) as client:
            return await client.call_tool(tool, arguments)


def call(tool: str, arguments: dict | None = None, token: str | None = None) -> dict:
    """Call a tool and return its structured answer: {"status": "ok", ...} or {"status": "error", ...}."""
    result = asyncio.run(call_async(tool, arguments or {}, token))
    if result.is_error:  # the arguments were rejected before the tool ran
        return {"status": "rejected", "message": result.content[0].text}
    return result.structured_content


def count_appointments(tool_db) -> int:
    with tool_db() as session:
        return session.scalar(select(func.count()).select_from(Appointment))  # pylint: disable=not-callable


def first_free_slot(doctor_id="dr-raj-patel", appointment_type="follow_up", day="2026-10-26") -> str:
    slots = call("get_doctor_availability", {"doctor_id": doctor_id, "appointment_type": appointment_type,
                                             "day": day})["free_slots"]
    return slots[0]["starts_at"]


def propose(token, starts_at, **changes) -> dict:
    arguments = {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up", "starts_at": starts_at, **changes}
    return call("propose_appointment", arguments, token)


# ---------- What the server offers ----------

def test_the_server_lists_every_tool(tool_db):
    async def names():
        async with Client(mcp_server.server) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    assert asyncio.run(names()) == {
        "list_departments", "search_doctors", "get_doctor_availability", "list_my_appointments",
        "get_appointment_details", "propose_appointment", "create_appointment", "cancel_appointment"}


def test_no_tool_takes_an_identity_argument():
    # Who is asking comes only from the session token: no tool lets the caller say who they are.
    async def properties():
        async with Client(mcp_server.server) as client:
            return {name for tool in (await client.list_tools()).tools
                    for name in tool.input_schema.get("properties", {})}

    assert not properties_named_like_identity(asyncio.run(properties()))


def properties_named_like_identity(names: set[str]) -> set[str]:
    return {name for name in names if any(word in name for word in ("token", "actor", "date_of_birth", "user"))}


# ---------- Read-only tools: no sign-in needed ----------

def test_departments_include_their_appointment_types(tool_db):
    result = call("list_departments")
    orthopedics = next(d for d in result["departments"] if d["department_id"] == "orthopedics")
    assert result["status"] == "ok"
    assert {"type": "follow_up", "duration_minutes": 20} in orthopedics["appointment_types"]


def test_doctor_search_handles_misspelled_names(tool_db):
    result = call("search_doctors", {"name": "Dr. Akhofer"})
    assert result["name_match"] == "possible"
    assert [doctor["name"] for doctor in result["doctors"]] == ["Dr. Chidi Okafor"]


def test_doctor_search_filters_by_language(tool_db):
    doctors = call("search_doctors", {"language": "mandarin"})["doctors"]
    assert "Dr. Maya Chen" in [doctor["name"] for doctor in doctors]
    assert all("Mandarin" in doctor["languages"] for doctor in doctors)


def test_availability_leaves_out_booked_times(tool_db):
    # A-0005: Dr. Raj Patel is booked on Friday 30 October at 08:00-08:20.
    starts = [slot["starts_at"] for slot in call("get_doctor_availability", {
        "doctor_id": "dr-raj-patel", "appointment_type": "follow_up", "day": "2026-10-30"})["free_slots"]]
    assert "2026-10-30T08:00-07:00" not in starts
    assert "2026-10-30T08:30-07:00" in starts


def test_availability_without_a_day_gives_the_next_free_times(tool_db):
    result = call("get_doctor_availability", {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up"})
    assert len(result["free_slots"]) == 5
    assert all(datetime.fromisoformat(slot["starts_at"]) > NOW for slot in result["free_slots"])


def test_unknown_doctor_is_a_clear_error(tool_db):
    result = call("get_doctor_availability", {"doctor_id": "dr-nobody", "appointment_type": "follow_up"})
    assert result == {"status": "error", "code": "doctor_not_found", "message": "There is no doctor with the ID "
                                                                                 "'dr-nobody'."}


@pytest.mark.parametrize("tool, arguments", [
    ("get_doctor_availability", {"doctor_id": "Robert'); DROP TABLE appointments;--", "appointment_type": "x"}),
    ("get_appointment_details", {"appointment_id": "all"}),
    ("propose_appointment", {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up",
                             "starts_at": "next Monday"}),
    ("propose_appointment", {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up",
                             "starts_at": "2026-10-26T09:00", "mode": "home_visit"}),
    ("create_appointment", {"proposal_id": "yes"}),
])
def test_malformed_arguments_are_rejected_before_the_tool_runs(tool_db, tool, arguments):
    assert call(tool, arguments)["status"] == "rejected"


# ---------- Identity: every patient tool checks the session token ----------

@pytest.mark.parametrize("tool, arguments", [
    ("list_my_appointments", {}),
    ("get_appointment_details", {"appointment_id": "A-0001"}),
    ("propose_appointment", {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up",
                             "starts_at": "2026-10-26T09:00"}),
    ("create_appointment", {"proposal_id": "prop-0123456789abcdef"}),
    ("cancel_appointment", {"appointment_id": "A-0001"}),
])
def test_patient_tools_refuse_without_a_valid_token(tool_db, tool, arguments):
    expired = token_for(tool_db, "P-1001", now=utc_now() - timedelta(hours=1))
    for token in (None, "not-a-token", expired):
        assert call(tool, arguments, token)["code"] == "invalid_session", token


def test_tools_refuse_a_disabled_account(tool_db):
    token = token_for(tool_db, "P-1001")
    with tool_db() as session:
        session.get(User, account_for(tool_db, "P-1001").id).is_active = False
        session.commit()
    assert call("list_my_appointments", token=token)["code"] == "invalid_session"


def test_tools_refuse_a_token_from_before_a_password_change(tool_db):
    old_token = token_for(tool_db, "P-1001")
    with tool_db() as session:
        session.get(User, account_for(tool_db, "P-1001").id).token_version += 1  # what change_password does
        session.commit()
    assert call("list_my_appointments", token=old_token)["code"] == "invalid_session"


def test_who_is_asking_comes_from_the_account_not_the_token_claims(tool_db):
    # Even a (correctly signed) token naming another patient only ever acts for its own account's patient.
    token = token_for(tool_db, "P-1001", patient_id="P-1005")
    result = call("list_my_appointments", token=token)
    assert "P-1005" not in {appointment["patient_id"] for appointment in result["appointments"]}


def test_bookings_and_cancellations_are_audited(tool_db):
    token = token_for(tool_db, "P-1019")
    booked = call("create_appointment", {"proposal_id": propose(token, first_free_slot())["proposal_id"]}, token)
    call("cancel_appointment", {"appointment_id": booked["appointment"]["appointment_id"]}, token)

    with tool_db() as session:
        events = session.scalars(select(AuditEvent).order_by(AuditEvent.id)).all()
    assert [(event.action, event.target_id) for event in events] == [
        ("appointment.create", booked["appointment"]["appointment_id"]),
        ("appointment.cancel", booked["appointment"]["appointment_id"]),
    ]
    assert events[0].actor_user_id == account_for(tool_db, "P-1019").id


def test_patients_see_their_own_appointments_only(tool_db):
    mine = call("list_my_appointments", token=token_for(tool_db, "P-1001"))["appointments"]
    assert [appointment["appointment_id"] for appointment in mine] == ["A-0001", "A-0006"]


def test_guardians_also_see_their_childs_appointments(tool_db):
    # P-1005 is the guardian of P-1004 (born 2019), who has A-0004.
    theirs = call("list_my_appointments", token=token_for(tool_db, "P-1005"))["appointments"]
    assert [appointment["appointment_id"] for appointment in theirs] == ["A-0004"]


def test_someone_elses_appointment_is_reported_as_not_found(tool_db):
    result = call("get_appointment_details", {"appointment_id": "A-0002"}, token_for(tool_db, "P-1001"))
    assert result["code"] == "appointment_not_found"  # A-0002 is P-1002's: its existence isn't confirmed


# ---------- Booking: propose, then confirm ----------

def test_proposing_books_nothing_and_confirming_books_exactly_the_proposal(tool_db):
    token = token_for(tool_db, "P-1019")
    starts_at = first_free_slot()
    before = count_appointments(tool_db)

    proposal = propose(token, starts_at)
    assert proposal["status"] == "ok" and proposal["booked"] is False
    assert proposal["starts_at"] == starts_at and "Dr. Raj Patel" in proposal["summary"]
    assert count_appointments(tool_db) == before  # nothing booked yet

    booking = call("create_appointment", {"proposal_id": proposal["proposal_id"]}, token)
    assert booking["booked"] is True
    assert booking["appointment"]["starts_at"] == starts_at
    assert booking["appointment"]["patient_id"] == "P-1019"
    assert count_appointments(tool_db) == before + 1
    assert first_free_slot() != starts_at  # the slot is no longer offered


def test_confirming_twice_books_once(tool_db):
    token = token_for(tool_db, "P-1019")
    proposal_id = propose(token, first_free_slot())["proposal_id"]
    first = call("create_appointment", {"proposal_id": proposal_id}, token)
    again = call("create_appointment", {"proposal_id": proposal_id}, token)  # e.g. a retry after a timeout
    assert again["appointment"]["appointment_id"] == first["appointment"]["appointment_id"]


def test_only_the_person_who_proposed_can_confirm(tool_db):
    proposal_id = propose(token_for(tool_db, "P-1019"), first_free_slot())["proposal_id"]
    result = call("create_appointment", {"proposal_id": proposal_id}, token_for(tool_db, "P-1020"))
    assert result["code"] == "proposal_not_found"


def test_a_proposal_expires(tool_db, monkeypatch):
    token = token_for(tool_db, "P-1019")
    proposal_id = propose(token, first_free_slot())["proposal_id"]
    later = NOW + timedelta(minutes=proposals.PROPOSAL_MINUTES + 1)
    monkeypatch.setenv("CAREVOICE_NOW", later.replace(tzinfo=None).isoformat())
    assert call("create_appointment", {"proposal_id": proposal_id}, token)["code"] == "proposal_not_found"


def test_a_slot_taken_after_the_proposal_is_not_double_booked(tool_db):
    starts_at = first_free_slot()
    slow, fast = token_for(tool_db, "P-1019"), token_for(tool_db, "P-1020")
    slow_proposal = propose(slow, starts_at)["proposal_id"]
    fast_proposal = propose(fast, starts_at)["proposal_id"]
    assert call("create_appointment", {"proposal_id": fast_proposal}, fast)["booked"] is True
    assert call("create_appointment", {"proposal_id": slow_proposal}, slow)["code"] == "slot_unavailable"


def test_booking_for_another_adult_is_not_authorized(tool_db):
    # Naming a patient ID in a tool call is not enough: P-1019 is not P-1001's guardian.
    result = propose(token_for(tool_db, "P-1019"), first_free_slot(), patient_id="P-1001")
    assert result["code"] == "not_authorized"


def test_a_guardian_can_book_for_their_child(tool_db):
    starts_at = first_free_slot("dr-aisha-rahman", "follow_up", "2026-10-26")
    proposal = call("propose_appointment", {"doctor_id": "dr-aisha-rahman", "appointment_type": "follow_up",
                                            "starts_at": starts_at, "patient_id": "P-1004"},
                    token_for(tool_db, "P-1005"))
    assert proposal["status"] == "ok" and proposal["patient_id"] == "P-1004"


def test_booking_rules_still_apply_through_the_tools(tool_db):
    token = token_for(tool_db, "P-1019")
    assert propose(token, "2026-10-26T09:10")["code"] == "invalid_time"      # not on the 15-minute grid
    assert propose(token, "2026-10-19T09:00")["code"] == "invalid_time"      # in the past
    assert propose(token, "2026-10-26T23:00")["code"] == "outside_schedule"


# ---------- Cancelling ----------

def test_cancelling_with_enough_notice_is_free(tool_db):
    result = call("cancel_appointment", {"appointment_id": "A-0001"}, token_for(tool_db, "P-1001"))
    assert result["cancelled"] is True and result["late_cancellation_fee_usd"] == 0
    with tool_db() as session:
        assert session.get(Appointment, "A-0001").status == "cancelled"


def test_cancelling_late_reports_the_fee(tool_db):
    # A-0015 is tomorrow at 11:00: less than 24 hours away.
    result = call("cancel_appointment", {"appointment_id": "A-0015"}, token_for(tool_db, "P-1015"))
    assert result["late_cancellation_fee_usd"] == 25


def test_nobody_can_cancel_someone_elses_appointment(tool_db):
    result = call("cancel_appointment", {"appointment_id": "A-0001"}, token_for(tool_db, "P-1019"))
    assert result["code"] == "appointment_not_found"
    with tool_db() as session:
        assert session.get(Appointment, "A-0001").status == "booked"


# ---------- Failures ----------

def test_a_database_outage_is_reported_not_crashed(tool_db, monkeypatch):
    unreachable = create_engine("postgresql+psycopg://nobody:wrong@127.0.0.1:1/none", connect_args={
        "connect_timeout": 1})
    monkeypatch.setattr(mcp_server, "database", sessionmaker(bind=unreachable))
    result = call("get_doctor_availability", {"doctor_id": "dr-raj-patel", "appointment_type": "follow_up",
                                              "day": "2026-10-26"})
    assert result["code"] == "service_unavailable"


# ---------- The web server: the tools at /mcp/ ----------


def test_the_web_server_serves_the_tools_at_mcp(tool_db):
    async def list_departments_via_main_app():
        async with main.app.router.lifespan_context(main.app), httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=main.app), base_url="http://127.0.0.1:8010") as http:
            async with Client(streamable_http_client(f"{URL}/", http_client=http)) as client:
                return (await client.call_tool("list_departments", {})).structured_content

    assert asyncio.run(list_departments_via_main_app())["status"] == "ok"


def test_the_tools_refuse_requests_from_other_websites(tool_db):
    # DNS-rebinding protection: a web page on another site can't reach the local tools through your browser.
    async def post_from(origin: str) -> int:
        app = mcp_server.server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True,
                                                    json_response=True)
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8010") as http:
            response = await http.post("/mcp", json={}, headers={
                "Origin": origin, "Accept": "application/json, text/event-stream"})
            return response.status_code

    assert asyncio.run(post_from("http://evil.example")) == 403
    assert asyncio.run(post_from("http://127.0.0.1:8010")) != 403  # the same request from this app is allowed
