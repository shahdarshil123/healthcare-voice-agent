"""Tests for the signed session tokens (app/sessions.py). No database or model needed."""

import base64
import json
from datetime import datetime, timedelta, timezone

import pytest

from app import sessions
from app.sessions import SESSION_MINUTES, InvalidSession, issue_token, read_token

NOW = datetime(2026, 10, 20, 19, 0, tzinfo=timezone.utc)


def test_a_fresh_token_says_who_it_was_issued_to():
    assert read_token(issue_token("P-1001", NOW), NOW) == "P-1001"


def test_a_token_expires_after_the_session_length():
    token = issue_token("P-1001", NOW)
    assert read_token(token, NOW + timedelta(minutes=SESSION_MINUTES - 1)) == "P-1001"
    with pytest.raises(InvalidSession, match="expired"):
        read_token(token, NOW + timedelta(minutes=SESSION_MINUTES))


def test_changing_the_patient_id_breaks_the_signature():
    # Rewrite the payload to claim another patient, keeping the original signature.
    payload, signature = issue_token("P-1001", NOW).split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["patient_id"] = "P-1002"
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    with pytest.raises(InvalidSession, match="not valid"):
        read_token(f"{forged}.{signature}", NOW)


def test_extending_the_expiry_breaks_the_signature():
    payload, signature = issue_token("P-1001", NOW).split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["expires_at"] = (NOW + timedelta(days=365)).isoformat()
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    with pytest.raises(InvalidSession, match="not valid"):
        read_token(f"{forged}.{signature}", NOW)


def test_a_token_signed_with_another_key_is_rejected(monkeypatch):
    token = issue_token("P-1001", NOW)
    monkeypatch.setattr(sessions, "SECRET", b"a-different-server-key")  # e.g. after a restart
    with pytest.raises(InvalidSession, match="not valid"):
        read_token(token, NOW)


@pytest.mark.parametrize("junk", ["", "hello", "a.b.c", "!!!.???", "P-1001"])
def test_malformed_tokens_are_rejected(junk):
    with pytest.raises(InvalidSession):
        read_token(junk, NOW)
