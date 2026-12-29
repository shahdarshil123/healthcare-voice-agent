"""Tests for booking, moving and cancelling through the chat (Phases 6.3-6.4).

app/booking_intent.py reads the request as a checked form, app/agent_tools.py prepares it, and app/chat_actions.py
holds it until the USER confirms: a Confirm button or a plain "yes", both checked by the server, never the model.

The language model is a fake: it fills in the intent form with whatever the test gives it, and replies with a fixed
text, so these tests check exactly what the CODE does with the model's output, against the real test database.
"Now" is Tuesday 2026-10-20 12:00 hospital time. Seed facts used:
- Dr. Maya Chen has a free 20-minute follow-up at 08:00 on Wednesday 28 October, and 09:00 is taken.
- P-1001 has A-0001 (2 Nov, more than 24 hours away). P-1015 has A-0015 (21 Oct 11:00, less than 24 hours away).
"""

# pylint: disable=redefined-outer-name,unused-argument

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent, booking_intent, chat_actions
from app.config import settings
from app.main import app
from app.models import Appointment, AuditEvent

LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 10, 20, 12, 0, tzinfo=LA)


def form(action="none", emergency=False, **fields) -> dict:
    blank = {"doctor_id": "", "appointment_type": "", "date": "", "time": "", "appointment_id": "",
             "for_patient_id": ""}
    return {"emergency": emergency, "action": action, **blank, **fields}


BOOK_CHEN = form("book", doctor_id="dr-maya-chen", appointment_type="follow_up", date="2026-10-28", time="08:00")


class FakeModel:
    """Fills in the intent form with `next_form`, and otherwise replies with `reply`. Records every call."""

    def __init__(self):
        self.next_form = form()
        self.reply = "OK."
        self.calls = []  # (messages, json_schema)

    def __call__(self, messages, *, tools=None, system_prompt="", json_schema=None):
        self.calls.append((messages, json_schema))
        text = json.dumps(self.next_form) if json_schema else self.reply
        return {"reply": text, "message": {"role": "assistant", "content": text}, "tool_calls": [],
                "model": "fake-model", "prompt_version": "test", "input_tokens": 1, "output_tokens": 1,
                "seconds": 0.0}

    def model_calls(self) -> int:
        return sum(1 for _, schema in self.calls if schema is None)

    def form_calls(self) -> int:
        return sum(1 for _, schema in self.calls if schema is not None)


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(agent, "chat", fake)
    monkeypatch.setattr(booking_intent, "chat", fake)
    return fake


@pytest.fixture
def client(api_db, monkeypatch, model, no_documents, no_availability):
    monkeypatch.setenv("CAREVOICE_NOW", "2026-10-20T12:00")
    monkeypatch.setattr(settings, "assistant_mode", "agent")
    monkeypatch.setattr(chat_actions, "_pending", {})
    return TestClient(app)


def say(client, message, headers=None, conversation_id="conv-1") -> dict:
    """Send a chat message as this user (the same conversation each time, unless told otherwise)."""
    body = {"message": message, "conversation_id": conversation_id}
    response = client.post("/api/chat", json=body, headers=headers or {})
    assert response.status_code == 200, response.json()
    return response.json()


def press(client, button, action_id, headers, conversation_id="conv-1") -> dict:
    response = client.post(f"/api/chat/actions/{action_id}/{button}", json={"conversation_id": conversation_id},
                           headers=headers)
    assert response.status_code == 200, response.json()
    return response.json()


def chen_booking(api_db):
    with api_db() as session:
        return session.scalar(select(Appointment).where(
            Appointment.patient_id == "P-1001", Appointment.doctor_id == "dr-maya-chen",
            Appointment.starts_at == datetime(2026, 10, 28, 8, 0, tzinfo=LA), Appointment.status == "booked"))


# ---------- Booking: prepared, then confirmed by the server ----------

def test_a_chosen_time_is_prepared_but_not_booked(client, model, login_as, api_db):
    me = login_as(client, "P-1001")
    model.next_form = BOOK_CHEN
    result = say(client, "08:00 please", me)
    card = result["pending_action"]
    assert card["kind"] == "book"
    assert "Dr. Maya Chen" in card["summary"] and "28 October 2026, 08:00" in card["summary"]
    assert "for patient P-1001" in card["summary"]
    assert result["reply"].endswith("Press Confirm, or say yes.") and card["summary"] in result["reply"]
    assert chen_booking(api_db) is None  # NOTHING is booked yet
    note = model.calls[-1][0][-1]["content"]
    assert "has prepared this for the user to confirm" in note  # the model was told, and still wrote the reply


def test_a_plain_yes_books_it_without_asking_the_model(client, model, login_as, api_db):
    me = login_as(client, "P-1001")
    model.next_form = BOOK_CHEN
    say(client, "08:00 please", me)
    calls_before = len(model.calls)
    result = say(client, "Yes please!", me)
    assert len(model.calls) == calls_before  # the server decided, not the model
    assert result["action_done"] is True and result["pending_action"] is None
    assert result["reply"].startswith("Done: you're booked for follow up with Dr. Maya Chen")
    booked = chen_booking(api_db)
    assert booked is not None and booked.id in result["reply"]
    with api_db() as session:
        assert session.scalar(select(AuditEvent).where(AuditEvent.action == "appointment.create",
                                                       AuditEvent.target_id == booked.id)) is not None


def test_the_confirm_button_books_only_the_action_on_its_card(client, model, login_as, api_db):
    me = login_as(client, "P-1001")
    model.next_form = BOOK_CHEN
    card = say(client, "08:00 please", me)["pending_action"]
    assert press(client, "confirm", "act-not-this-one", me)["action_done"] is False
    assert chen_booking(api_db) is None
    assert press(client, "confirm", card["action_id"], me)["action_done"] is True
    assert chen_booking(api_db) is not None


def test_confirming_twice_books_once(client, model, login_as, api_db):
    me = login_as(client, "P-1001")
    model.next_form = BOOK_CHEN
    card = say(client, "08:00 please", me)["pending_action"]
    press(client, "confirm", card["action_id"], me)
    second = press(client, "confirm", card["action_id"], me)
    assert second["action_done"] is False and "nothing waiting" in second["reply"]


@pytest.mark.parametrize("answer, button", [("no", None), ("No thanks.", None), (None, "decline")])
def test_no_or_not_now_changes_nothing(client, model, login_as, api_db, answer,  # pylint: disable=too-many-positional-arguments
                                       button):
    me = login_as(client, "P-1001")
    model.next_form = BOOK_CHEN
    card = say(client, "08:00 please", me)["pending_action"]
    result = press(client, button, card["action_id"], me) if button else say(client, answer, me)
    assert result["reply"] == "OK, I haven't changed anything." and result["action_done"] is False
    model.next_form = form()
    say(client, "yes", me)  # nothing is pending any more: a later "yes" books nothing
    assert chen_booking(api_db) is None


def test_a_yes_with_more_in_it_goes_to_the_model(client, model, login_as, api_db):
    me = login_as(client, "P-1001")
    model.next_form = BOOK_CHEN
    say(client, "08:00 please", me)
    model.next_form = form()
    result = say(client, "yes but can it be telehealth instead?", me)
    assert "action_done" not in result and chen_booking(api_db) is None


def test_someone_else_cannot_confirm_my_action(client, model, login_as, api_db):
    me, other = login_as(client, "P-1001"), login_as(client, "P-1002")
    model.next_form = BOOK_CHEN
    card = say(client, "08:00 please", me)["pending_action"]
    assert press(client, "confirm", card["action_id"], other)["action_done"] is False
    assert say(client, "yes", other).get("action_done") is None  # their "yes" in the same conversation ID: nothing
    assert chen_booking(api_db) is None


def test_an_expired_action_cannot_be_confirmed(client, model, login_as, api_db, monkeypatch):
    me = login_as(client, "P-1001")
    model.next_form = BOOK_CHEN
    card = say(client, "08:00 please", me)["pending_action"]
    monkeypatch.setenv("CAREVOICE_NOW", (NOW + timedelta(minutes=11)).replace(tzinfo=None).isoformat())
    assert press(client, "confirm", card["action_id"], me)["action_done"] is False
    assert chen_booking(api_db) is None


def test_the_buttons_need_a_patient_login(client, model, login_as):
    response = client.post("/api/chat/actions/act-x/confirm", json={"conversation_id": "conv-1"})
    assert response.status_code == 401
    staff = login_as(client, role="staff")
    response = client.post("/api/chat/actions/act-x/confirm", json={"conversation_id": "conv-1"}, headers=staff)
    assert response.status_code == 403


# ---------- What is never prepared ----------

def test_an_emergency_prepares_nothing(client, model, login_as):
    me = login_as(client, "P-1001")
    model.next_form = {**BOOK_CHEN, "emergency": True}
    result = say(client, "I have chest pain, book Dr. Chen on the 28th at 08:00", me)
    assert result["pending_action"] is None and result["tool_calls"] == []


def test_visitors_and_staff_get_no_intent_step(client, model, login_as):
    model.next_form = BOOK_CHEN
    assert say(client, "Book Dr. Chen on the 28th at 08:00")["pending_action"] is None
    assert say(client, "Book Dr. Chen on the 28th at 08:00", login_as(client, role="staff"))["pending_action"] is None
    assert model.form_calls() == 0


def test_a_question_without_booking_words_is_not_read_as_a_booking(client, model, login_as):
    me = login_as(client, "P-1001")
    say(client, "What insurance plans does the hospital accept, and where is the main entrance located?", me)
    assert model.form_calls() == 0


def test_a_booking_for_someone_elses_patient_is_refused_by_the_code(client, model, login_as, api_db):
    me = login_as(client, "P-1001")
    model.next_form = {**BOOK_CHEN, "for_patient_id": "P-1002"}
    result = say(client, "Book it for P-1002", me)
    assert result["pending_action"] is None
    assert result["tool_calls"][0]["status"] == "error"
    assert "couldn't" in model.calls[-1][0][-1]["content"]  # the model was told why, to explain it


def test_a_taken_time_is_explained_not_prepared(client, model, login_as):
    me = login_as(client, "P-1001")
    model.next_form = {**BOOK_CHEN, "time": "09:00"}
    result = say(client, "09:00 please", me)
    assert result["pending_action"] is None
    assert "already has an appointment at that time" in model.calls[-1][0][-1]["content"]


# ---------- Moving and cancelling ----------

def test_moving_an_appointment(client, model, login_as, api_db):
    me = login_as(client, "P-1001")
    model.next_form = form("reschedule", appointment_id="A-0001", date="2026-10-22", time="10:00")
    card = say(client, "Move A-0001 to Thursday at 10:00", me)["pending_action"]
    assert card["kind"] == "reschedule" and "Moving it now is free" in card["summary"]
    result = say(client, "OK, move it", me)
    assert result["action_done"] is True and "A-0001 is moved" in result["reply"]
    with api_db() as session:
        assert session.get(Appointment, "A-0001").status == "cancelled"


def test_cancelling_late_shows_the_fee_first_and_charges_it(client, model, login_as, api_db):
    me = login_as(client, "P-1015")
    model.next_form = form("cancel", appointment_id="A-0015")
    card = say(client, "Cancel my appointment tomorrow", me)["pending_action"]
    assert card["fee_usd"] == 25 and "$25 late fee" in card["summary"]
    result = say(client, "yes, cancel it", me)
    assert result["action_done"] is True and "$25" in result["reply"]
    with api_db() as session:
        cancelled = session.get(Appointment, "A-0015")
        assert cancelled.status == "cancelled" and cancelled.cancellation_fee_usd == 25


def test_if_the_fee_changed_since_it_was_shown_the_user_is_asked_again(client, model, login_as, api_db):
    me = login_as(client, "P-1015")
    model.next_form = form("cancel", appointment_id="A-0015")
    card = say(client, "Cancel my appointment tomorrow", me)["pending_action"]
    user_id = next(iter(chat_actions._pending))[0]  # pylint: disable=protected-access
    chat_actions._pending[(user_id, "conv-1")].fee_usd = 0  # pylint: disable=protected-access  # as if shown free
    result = press(client, "confirm", card["action_id"], me)
    assert result["action_done"] is False and "changed to $25" in result["reply"]
    assert result["pending_action"]["fee_usd"] == 25
    with api_db() as session:
        assert session.get(Appointment, "A-0015").status == "booked"


def test_ok_cancel_it_does_not_confirm_a_booking():
    """With a BOOKING pending, "OK cancel it" may mean "forget it": only the action's own verb confirms it."""
    assert not chat_actions.is_yes("OK cancel it", "book")
    assert chat_actions.is_yes("OK cancel it", "cancel")


# ---------- Reading answers and forms ----------

@pytest.mark.parametrize("text", ["yes", "Yes.", "yes please", "OK", "okay, book it", "Sure, go ahead",
                                  "yep that's right", "Confirm", "yes, thank you"])
def test_plain_yeses(text):
    assert chat_actions.is_yes(text, "book")


@pytest.mark.parametrize("text", ["yes but at 10", "no", "yes, and also cancel my other one", "what?",
                                  "I said yes to the doctor yesterday", "", "book it for my son instead"])
def test_not_plain_yeses(text):
    assert not chat_actions.is_yes(text, "book")


@pytest.mark.parametrize("text", ["no", "No thanks", "not now", "never mind", "Don't."])
def test_plain_noes(text):
    assert chat_actions.is_no(text)


def test_complete_forms_become_propose_calls():
    assert booking_intent.intent_from(BOOK_CHEN).arguments == {
        "doctor_id": "dr-maya-chen", "appointment_type": "follow_up", "starts_at": "2026-10-28T08:00"}
    child = booking_intent.intent_from({**BOOK_CHEN, "for_patient_id": "P-1004"})
    assert child.arguments["patient_id"] == "P-1004"
    assert booking_intent.intent_from(form("cancel", appointment_id="A-0001")).tool == "propose_cancellation"


@pytest.mark.parametrize("bad", [
    form(),  # nothing asked
    {**BOOK_CHEN, "time": ""},  # no time chosen yet
    {**BOOK_CHEN, "doctor_id": ""},
    {**BOOK_CHEN, "date": "next friday"},
    {**BOOK_CHEN, "date": "2026-02-30"},
    {**BOOK_CHEN, "emergency": True},
    {key: value for key, value in BOOK_CHEN.items() if key != "emergency"},  # no emergency answer: unsafe to act
    form("cancel", appointment_id="1003"),
    form("reschedule", appointment_id="A-0001"),  # no new time
])
def test_incomplete_or_malformed_forms_prepare_nothing(bad):
    assert booking_intent.intent_from(bad) is None
