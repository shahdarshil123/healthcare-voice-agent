"""Signed, short-lived session tokens: how the server tells the tools who the user is.

After a user proves who they are (app/appointments.authenticate), the server issues a token that says
"this is patient P-1001 until 12:15", plus a signature only this server can make (HMAC-SHA256 with a secret key).
Changing any character of the token breaks the signature, so an LLM can't create, edit, or extend one.

Development only: tokens are issued for the fictional patients in data/synthetic.
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta

SESSION_MINUTES = 15

# Set CAREVOICE_SESSION_SECRET to keep tokens valid across server restarts; otherwise each run makes a new random
# key, and every earlier token stops working (fine for local development).
SECRET = os.environ.get("CAREVOICE_SESSION_SECRET", "").encode() or secrets.token_bytes(32)


class InvalidSession(Exception):
    code = "invalid_session"


def to_text(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def from_text(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def signature_of(payload: bytes) -> str:
    return to_text(hmac.new(SECRET, payload, hashlib.sha256).digest())


def issue_token(patient_id: str, now: datetime) -> str:
    """A token for a patient who has just been authenticated. Call only after authenticate() succeeds."""
    claims = {"patient_id": patient_id, "expires_at": (now + timedelta(minutes=SESSION_MINUTES)).isoformat()}
    payload = json.dumps(claims, separators=(",", ":")).encode()
    return f"{to_text(payload)}.{signature_of(payload)}"


def read_token(token: str, now: datetime) -> str:
    """The patient ID inside a valid, unexpired token. Anything else raises InvalidSession."""
    try:
        encoded_payload, signature = token.split(".")
        payload = from_text(encoded_payload)
    except (ValueError, binascii.Error) as error:
        raise InvalidSession("The session token is malformed.") from error

    # compare_digest takes the same time whether the first or the last character differs, so an attacker
    # can't guess a valid signature one character at a time by measuring how long the check takes.
    if not hmac.compare_digest(signature, signature_of(payload)):
        raise InvalidSession("The session token is not valid.")

    claims = json.loads(payload)
    if now >= datetime.fromisoformat(claims["expires_at"]):
        raise InvalidSession("The session has expired. Please sign in again.")
    return claims["patient_id"]
