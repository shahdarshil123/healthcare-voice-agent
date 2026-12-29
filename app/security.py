"""Security building blocks: password hashing, access tokens (JWT), and refresh tokens.

PASSWORDS are stored as Argon2 hashes. A hash is one-way: the server can check a password against it, but nobody
(not even someone who steals the database) can turn it back into the password. Argon2 is deliberately slow and
memory-hungry, which makes guessing billions of passwords impractical.

ACCESS TOKENS are JWTs (JSON Web Tokens): a small JSON document, e.g. {"sub": "12", "role": "admin", "exp": ...},
plus a signature made with the server's secret key (HS256). Anyone can READ a JWT, but changing any character
breaks the signature, so nobody without the key can create, edit or extend one. They expire after 15 minutes.

REFRESH TOKENS are long random strings (not JWTs). The browser keeps one in a cookie and trades it for a new access
token. The database stores only its SHA-256 hash, so a leaked database doesn't leak working tokens.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.config import settings

# The key that signs access tokens. Empty setting (development): a random key, so restarting logs everyone out.
SECRET_KEY = settings.secret_key or secrets.token_urlsafe(48)
ALGORITHM = "HS256"
ISSUER = "carevoice"

_hasher = PasswordHasher()  # argon2-cffi's defaults follow the current OWASP recommendation (Argon2id)

# Compared against when an email doesn't exist, so "no such user" takes as long as "wrong password" and an
# attacker can't discover which emails have accounts by timing the response.
_DUMMY_HASH = _hasher.hash("not-a-real-password-just-for-timing")


class InvalidSession(Exception):
    """The access token is missing, malformed, forged, expired, or no longer valid."""

    code = "invalid_session"


def utc_now() -> datetime:
    """The real current time. Login lifetimes always use real time (tests replace this function)."""
    return datetime.now(UTC)


# ---------- Passwords ----------

def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """True if the password matches. Pass None for a user that doesn't exist: it still takes the same time."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """True if the hash was made with older, weaker settings; re-hash it at the next successful login."""
    return _hasher.check_needs_rehash(password_hash)


# ---------- Access tokens (JWT) ----------

@dataclass(frozen=True)
class AccessClaims:
    """What a valid access token says about its user."""

    user_id: int
    role: str
    patient_id: str | None
    token_version: int


def create_access_token(*, user_id: int, role: str, patient_id: str | None, token_version: int,
                        now: datetime | None = None) -> str:
    now = now or utc_now()
    claims = {
        "iss": ISSUER,
        "sub": str(user_id),  # "subject": who the token is about
        "role": role,
        "pid": patient_id,
        "ver": token_version,
        "type": "access",
        "iat": now,  # issued at
        "exp": now + timedelta(minutes=settings.access_token_minutes),  # expires at
    }
    return jwt.encode(claims, SECRET_KEY, algorithm=ALGORITHM)


def decode_access_token(token: str) -> AccessClaims:
    """Check the signature, expiry and type, and return the claims. Raises InvalidSession for anything else.

    This only proves the server issued the token. Whether the user is STILL allowed in (not disabled, password
    not changed since) is checked against the database by app/auth.py on every request.
    """
    try:
        # algorithms=[...] is essential: never let the token itself choose how it's checked (e.g. "none").
        claims = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM], issuer=ISSUER,
                            options={"require": ["exp", "iat", "sub", "iss"]})
    except jwt.ExpiredSignatureError as error:
        raise InvalidSession("Your session has expired. Please sign in again.") from error
    except jwt.PyJWTError as error:
        raise InvalidSession("Please sign in again: the session token is not valid.") from error
    if claims.get("type") != "access":
        raise InvalidSession("Please sign in again: the session token is not valid.")
    return AccessClaims(user_id=int(claims["sub"]), role=claims["role"], patient_id=claims.get("pid"),
                        token_version=int(claims["ver"]))


# ---------- Refresh tokens ----------

def new_refresh_token() -> str:
    """256 random bits: impossible to guess."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    """SHA-256 is right here (unlike for passwords): the token is already random, so there's nothing to guess."""
    return hashlib.sha256(token.encode()).hexdigest()


def new_token_family() -> str:
    return secrets.token_hex(16)
