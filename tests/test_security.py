"""Tests for the security building blocks (app/security.py): passwords and tokens. No database needed."""

import base64
import json
from datetime import timedelta

import jwt
import pytest

from app import security
from app.security import (InvalidSession, create_access_token, decode_access_token, hash_password,
                          hash_refresh_token, new_refresh_token, utc_now, verify_password)


def token(**changes) -> str:
    claims = {"user_id": 7, "role": "patient", "patient_id": "P-1001", "token_version": 0, **changes}
    return create_access_token(**claims)


# ---------- Passwords ----------

def test_a_password_is_stored_as_an_argon2_hash_never_as_itself():
    stored = hash_password("correct horse battery staple")
    assert stored.startswith("$argon2id$")
    assert "correct horse" not in stored


def test_the_same_password_hashes_differently_each_time():
    # A random "salt" is mixed in, so two users with the same password don't have the same hash.
    assert hash_password("same password here") != hash_password("same password here")


def test_verify_password():
    stored = hash_password("correct horse battery staple")
    assert verify_password(stored, "correct horse battery staple")
    assert not verify_password(stored, "Correct horse battery staple")
    assert not verify_password("not-a-hash", "anything")


def test_an_unknown_user_never_verifies_even_with_the_dummy_password():
    assert not verify_password(None, "not-a-real-password-just-for-timing")


# ---------- Access tokens ----------

def test_a_token_carries_who_the_user_is():
    claims = decode_access_token(token())
    assert (claims.user_id, claims.role, claims.patient_id, claims.token_version) == (7, "patient", "P-1001", 0)


def test_an_expired_token_is_refused():
    old = token(now=utc_now() - timedelta(hours=1))
    with pytest.raises(InvalidSession, match="expired"):
        decode_access_token(old)


def test_an_edited_token_is_refused():
    header, payload, signature = token().split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["role"] = "admin"  # try to promote ourselves
    edited = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    with pytest.raises(InvalidSession):
        decode_access_token(f"{header}.{edited}.{signature}")


def test_a_token_signed_with_another_key_is_refused():
    forged = jwt.encode({"sub": "7", "role": "admin", "ver": 0, "type": "access", "iss": "carevoice",
                         "iat": utc_now(), "exp": utc_now() + timedelta(minutes=5)}, "a-guessed-key-" * 3,
                        algorithm="HS256")
    with pytest.raises(InvalidSession):
        decode_access_token(forged)


def test_an_unsigned_token_is_refused():
    # The classic JWT attack: alg "none" means "no signature". It must never be accepted.
    unsigned = jwt.encode({"sub": "7", "role": "admin", "ver": 0, "type": "access", "iss": "carevoice",
                           "iat": utc_now(), "exp": utc_now() + timedelta(minutes=5)}, None, algorithm="none")
    with pytest.raises(InvalidSession):
        decode_access_token(unsigned)


def test_a_token_of_another_type_is_refused():
    other = jwt.encode({"sub": "7", "role": "admin", "ver": 0, "type": "refresh", "iss": "carevoice",
                        "iat": utc_now(), "exp": utc_now() + timedelta(minutes=5)}, security.SECRET_KEY,
                       algorithm="HS256")
    with pytest.raises(InvalidSession):
        decode_access_token(other)


@pytest.mark.parametrize("junk", ["", "abc", "a.b.c", "Bearer x"])
def test_junk_is_refused(junk):
    with pytest.raises(InvalidSession):
        decode_access_token(junk)


# ---------- Refresh tokens ----------

def test_refresh_tokens_are_random_and_stored_as_a_hash():
    first, second = new_refresh_token(), new_refresh_token()
    assert first != second and len(first) >= 40
    assert len(hash_refresh_token(first)) == 64 and first not in hash_refresh_token(first)
