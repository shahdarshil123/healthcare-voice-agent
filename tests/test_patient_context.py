"""Tests for Phase 6.1: the assistant knows who's asking (app/patient_context.py, app/api/assistant.py).

A FAKE language model records exactly what it was sent, so these tests check what the assistant is GIVEN: a signed-in
patient's own record, and nobody else's. "Now" is frozen at Tuesday 2026-10-20 12:00 hospital time. Seed facts:
- P-1001 (Daniel Okonkwo) has A-0001 (Dr. Elena Rivera, 2 Nov) and A-0006 (MRI, 4 Nov).
- P-1005 is the guardian of P-1004 (age 7), who has A-0004. P-1008 had A-0008 (completed, 13 Oct).
- P-1002 has A-0002: it must never show up for anyone else.
"""

# pylint: disable=redefined-outer-name,unused-argument

import io

import pytest
from fastapi.testclient import TestClient

from app.availability_lookup import current_time
from app.llm import SYSTEM_PROMPT
from app.main import app
from app.models import User
from app.patient_context import patient_facts


@pytest.fixture
def client(api_db, monkeypatch, fake_llm, no_documents, no_availability):
    monkeypatch.setenv("CAREVOICE_NOW", "2026-10-20T12:00")
    return TestClient(app)


def ask(client, message, headers=None, conversation_id=None):
    response = client.post("/api/chat", json={"message": message, "conversation_id": conversation_id},
                           headers=headers or {})
    assert response.status_code == 200, response.json()
    return response.json()


def sent_to_model(fake_llm) -> str:
    """The last message the model received (the question with its documents and lookups attached)."""
    return fake_llm.received[-1][-1]["content"]


# ---------- Who gets a patient context ----------

def test_a_visitor_who_isnt_signed_in_gets_no_patient_context(client, fake_llm):
    ask(client, "When is my next appointment?")

    assert "<patient_context>" not in sent_to_model(fake_llm)
    assert "Reminder:" not in sent_to_model(fake_llm)  # visitors get exactly the same message as before
    assert "How to use <patient_context>" not in sent_to_model(fake_llm)
    assert "patient_context" not in SYSTEM_PROMPT  # nor in the instructions everyone gets


def test_a_signed_in_patient_gets_their_own_record(client, fake_llm, login_as):
    ask(client, "When is my next appointment?", headers=login_as(client, "P-1001"))

    message = sent_to_model(fake_llm)
    assert "<patient_context>" in message
    assert "patient ID P-1001" in message
    assert "A-0001: Monday 02 November 2026, 10:00, follow up with Dr. Elena Rivera (Cardiology)" in message
    assert "A-0006" in message
    assert "call 911 immediately" in message  # the emergency reminder comes with the record
    assert "How to use <patient_context>" in message  # and so do the rules for using it
    assert "P-1002" not in message and "A-0002" not in message  # nobody else's record


def test_a_guardian_also_sees_their_childs_appointments(client, fake_llm, login_as):
    ask(client, "What appointments does my daughter have?", headers=login_as(client, "P-1005"))

    message = sent_to_model(fake_llm)
    assert "patient ID P-1004, age 7" in message
    assert "A-0004 (for " in message  # marked as the child's


def test_staff_get_no_patient_context(client, fake_llm, login_as):
    ask(client, "When is my next appointment?", headers=login_as(client, role="staff"))

    assert "<patient_context>" not in sent_to_model(fake_llm)


def test_an_expired_or_fake_login_is_refused_so_the_page_can_renew_it(client):
    response = client.post("/api/chat", json={"message": "Hello"}, headers={"Authorization": "Bearer not-a-token"})

    assert response.status_code == 401


def test_voice_chat_knows_the_patient_too(client, fake_llm, fake_speech, login_as):
    response = client.post("/api/voice-chat", headers=login_as(client, "P-1001"),
                           files={"file": ("recording.webm", io.BytesIO(b"fake audio"), "audio/webm")})

    assert response.status_code == 200
    assert "patient ID P-1001" in sent_to_model(fake_llm)


def test_patient_details_are_never_returned_as_facts_or_logged(client, login_as):
    result = ask(client, "When is my next appointment?", headers=login_as(client, "P-1001"))

    assert result["lookups"]["patient"] > 0  # the count is reported...
    assert not any("P-1001" in fact for fact in result["facts"])  # ...but not the details


# ---------- Conversations belong to their owner ----------

def test_someone_else_cant_continue_a_patients_conversation(client, fake_llm, login_as):
    patient = login_as(client, "P-1001")
    first = ask(client, "My appointment is with Dr. Rivera, right?", headers=patient)

    # A visitor (or another account) who learns the conversation ID gets an empty, new conversation.
    ask(client, "What did I just ask?", conversation_id=first["conversation_id"])
    assert len(fake_llm.received[-1]) == 1  # only the new message: no earlier turns

    ask(client, "And when is it?", headers=patient, conversation_id=first["conversation_id"])
    assert len(fake_llm.received[-1]) == 3  # the owner still has their earlier turn (question + answer)


# ---------- The summary itself ----------

def patient_user(patient_id: str) -> User:
    return User(id=1, email="x@example.com", full_name="X", role="patient", patient_id=patient_id)


def test_the_summary_includes_recent_visits_and_details_on_file(api_db, monkeypatch):
    monkeypatch.setenv("CAREVOICE_NOW", "2026-10-20T12:00")
    with api_db() as session:
        facts = patient_facts(session, patient_user("P-1008"), current_time())

    text = "\n".join(facts)
    assert "They have no upcoming appointments." in text
    assert "A-0008: Tuesday 13 October 2026, 09:00" in text and "status completed" in text
    assert "On file: phone" in text and "preferred language" in text


def test_the_summary_shows_a_late_cancellation_fee(api_db, monkeypatch, client, login_as):
    headers = login_as(client, "P-1015")
    client.post("/api/me/appointments/A-0015/cancel", headers=headers)  # tomorrow: the $25 late fee applies

    with api_db() as session:
        facts = patient_facts(session, patient_user("P-1015"), current_time())

    assert any("A-0015" in fact and "status cancelled, late cancellation fee $25" in fact for fact in facts)


def test_there_is_no_summary_without_a_patient_account(api_db):
    with api_db() as session:
        assert patient_facts(session, None, current_time()) == []
        assert patient_facts(session, User(id=2, email="s@example.com", full_name="S", role="staff"),
                             current_time()) == []


def test_the_cost_of_cancelling_is_worked_out_by_code_not_the_model(api_db, monkeypatch):
    monkeypatch.setenv("CAREVOICE_NOW", "2026-10-20T12:00")
    with api_db() as session:
        tomorrow = "\n".join(patient_facts(session, patient_user("P-1015"), current_time()))
        next_month = "\n".join(patient_facts(session, patient_user("P-1001"), current_time()))

    assert "A-0015" in tomorrow
    assert "costs a $25 late fee if done now, because this appointment starts in less than 24 hours" in tomorrow
    assert "Cancelling it, or moving it to any other time, is free if done now" in next_month
