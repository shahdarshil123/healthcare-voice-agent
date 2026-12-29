"""Accounts and logins: register, log in, refresh, log out, change password, and "who is this token for?".

This is the "service" behind /api/auth (app/api/auth.py) and the MCP tools. It knows nothing about HTTP.
Every function takes a database Session and COMMITS its own changes, including on failure where needed (a failed
login must still count towards the lockout and be written to the audit log).

How a login works:
1. login() checks the password and returns an ACCESS token (15 min, sent with every request) and a REFRESH token
   (7 days, kept in a cookie).
2. Every request: user_from_access_token() checks the token AND the database: the account must still be active,
   and its token_version must match (changing the password or disabling the account raises it, which instantly
   invalidates every access token issued before).
3. When the access token expires, refresh() trades the refresh token for a new pair. The old refresh token is
   revoked ("rotation"). If a revoked one is ever used again, it was copied, so the whole family is revoked.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.appointments import AuthenticationFailed, authenticate
from app.audit import RequestInfo, record
from app.config import settings
from app.errors import AppError, Conflict, Forbidden
from app.models import Patient, RefreshToken, User
from app.security import (InvalidSession, create_access_token, decode_access_token, hash_password,
                          hash_refresh_token, needs_rehash, new_refresh_token, new_token_family, utc_now,
                          verify_password)

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128


# ---------- Errors ----------

class InvalidCredentials(AppError):
    status_code = 401
    code = "invalid_credentials"


class AccountLocked(AppError):
    status_code = 423
    code = "account_locked"


class InvalidRefreshToken(AppError):
    status_code = 401
    code = "invalid_refresh_token"


class WeakPassword(AppError):
    status_code = 422
    code = "weak_password"


class PatientNotVerified(AppError):
    status_code = 400
    code = "patient_not_verified"


WRONG_EMAIL_OR_PASSWORD = "The email or password is incorrect."
SIGN_IN_AGAIN = "Please sign in again."


@dataclass
class Tokens:
    """What a successful login, registration or refresh returns."""

    user: User
    access_token: str
    refresh_token: str


# ---------- Helpers ----------

def normalize_email(email: str) -> str:
    return email.strip().lower()


def check_password_strength(password: str, email: str) -> None:
    """Length is what matters most (NIST guidance), not forced symbols. Also: not the email itself."""
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise WeakPassword(f"The password must be {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters long.")
    if password.strip().lower() == normalize_email(email):
        raise WeakPassword("The password can't be your email address.")


def issue_tokens(session: Session, user: User, family_id: str | None = None) -> Tokens:
    """A new access token and a new refresh token (saved as a hash) for the user. The caller commits."""
    refresh_token = new_refresh_token()
    session.add(RefreshToken(user_id=user.id, token_hash=hash_refresh_token(refresh_token),
                             family_id=family_id or new_token_family(),
                             expires_at=utc_now() + timedelta(days=settings.refresh_token_days)))
    access_token = create_access_token(user_id=user.id, role=user.role, patient_id=user.patient_id,
                                       token_version=user.token_version)
    return Tokens(user=user, access_token=access_token, refresh_token=refresh_token)


def revoke_refresh_tokens(session: Session, *, user_id: int | None = None, family_id: str | None = None) -> None:
    """Revoke every still-valid refresh token of a user, or of one family."""
    condition = RefreshToken.user_id == user_id if user_id is not None else RefreshToken.family_id == family_id
    session.execute(update(RefreshToken).where(condition, RefreshToken.revoked_at.is_(None))
                    .values(revoked_at=utc_now()))


def find_user_by_email(session: Session, email: str) -> User | None:
    return session.scalars(select(User).where(User.email == normalize_email(email))).one_or_none()


# ---------- Accounts ----------

def create_user(session: Session, *, email: str, password: str, full_name: str, role: str,
                patient_id: str | None = None, actor_user_id: int | None = None,
                info: RequestInfo | None = None) -> User:
    """Create an account (the caller commits). Used by registration, create_admin.py, and admins (Part D)."""
    check_password_strength(password, email)
    if find_user_by_email(session, email) is not None:
        raise Conflict("An account with this email already exists. Please sign in instead.")
    user = User(email=normalize_email(email), password_hash=hash_password(password), full_name=full_name.strip(),
                role=role, patient_id=patient_id, is_active=True, token_version=0, failed_login_attempts=0)
    session.add(user)
    try:
        session.flush()  # sends the INSERT now, so the database's rules run and user.id is known
    except IntegrityError as error:  # e.g. the same email registered at the same moment by another request
        session.rollback()
        raise Conflict("An account with this email already exists. Please sign in instead.") from error
    record(session, "user.create", actor_user_id=actor_user_id or user.id, target_type="user", target_id=user.id,
           info=info, role=role)
    return user


def register_patient(session: Session, *, email: str, password: str, patient_id: str, date_of_birth: date,
                     info: RequestInfo) -> Tokens:
    """Self sign-up: prove you are a patient (ID + date of birth, checked once), then choose an email and password."""
    try:
        authenticate(session, patient_id, date_of_birth)
    except AuthenticationFailed as error:
        record(session, "auth.register", outcome="failure", info=info, reason="patient_not_verified")
        session.commit()
        raise PatientNotVerified(str(error)) from error

    if session.scalars(select(User).where(User.patient_id == patient_id)).first() is not None:
        raise Conflict("This patient already has an account. Please sign in, or ask the front desk for help.")

    patient = session.get(Patient, patient_id)
    user = create_user(session, email=email, password=password, role="patient", patient_id=patient_id,
                       full_name=f"{patient.first_name} {patient.last_name}", info=info)
    record(session, "auth.register", actor_user_id=user.id, target_type="patient", target_id=patient_id, info=info)
    tokens = issue_tokens(session, user)
    session.commit()
    return tokens


# ---------- Logging in and out ----------

def login(session: Session, *, email: str, password: str, info: RequestInfo) -> Tokens:
    user = find_user_by_email(session, email)
    now = utc_now()

    if user is not None and user.locked_until is not None and user.locked_until > now:
        record(session, "auth.login", outcome="failure", actor_user_id=user.id, info=info, reason="locked")
        session.commit()
        minutes = max(1, round((user.locked_until - now).total_seconds() / 60))
        raise AccountLocked(f"Too many failed attempts. Please try again in {minutes} minutes.")

    # Always checks a hash, even for an unknown email, so both cases take the same time.
    if not verify_password(user.password_hash if user else None, password):
        if user is not None:
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= settings.max_failed_logins:
                user.locked_until = now + timedelta(minutes=settings.lockout_minutes)
                user.failed_login_attempts = 0
                record(session, "auth.account_locked", actor_user_id=user.id, target_type="user",
                       target_id=user.id, info=info)
        record(session, "auth.login", outcome="failure", actor_user_id=user.id if user else None, info=info,
               reason="wrong_password" if user else "unknown_email")
        session.commit()
        raise InvalidCredentials(WRONG_EMAIL_OR_PASSWORD)

    if not user.is_active:
        record(session, "auth.login", outcome="failure", actor_user_id=user.id, info=info, reason="disabled")
        session.commit()
        raise Forbidden("This account is disabled. Please contact the hospital.")

    user.failed_login_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    if needs_rehash(user.password_hash):  # upgrade old hashes while we know the password
        user.password_hash = hash_password(password)
    record(session, "auth.login", actor_user_id=user.id, info=info)
    tokens = issue_tokens(session, user)
    session.commit()
    return tokens


def refresh(session: Session, *, refresh_token: str | None, info: RequestInfo) -> Tokens:
    """Trade a refresh token for a new access token AND a new refresh token (the old one stops working)."""
    stored = None
    if refresh_token:
        stored = session.scalars(select(RefreshToken).where(
            RefreshToken.token_hash == hash_refresh_token(refresh_token))).one_or_none()
    if stored is None:
        raise InvalidRefreshToken(SIGN_IN_AGAIN)

    if stored.revoked_at is not None:
        # An already-used token came back: someone copied it. Log out every session in this family.
        revoke_refresh_tokens(session, family_id=stored.family_id)
        record(session, "auth.refresh_token_reused", outcome="failure", actor_user_id=stored.user_id, info=info)
        session.commit()
        raise InvalidRefreshToken(SIGN_IN_AGAIN)

    user = session.get(User, stored.user_id)
    if stored.expires_at <= utc_now() or user is None or not user.is_active:
        raise InvalidRefreshToken(SIGN_IN_AGAIN)

    stored.revoked_at = utc_now()
    tokens = issue_tokens(session, user, family_id=stored.family_id)
    session.commit()
    return tokens


def logout(session: Session, *, refresh_token: str | None, info: RequestInfo) -> None:
    """End this login (its refresh token family). Safe to call twice or with no token."""
    if not refresh_token:
        return
    stored = session.scalars(select(RefreshToken).where(
        RefreshToken.token_hash == hash_refresh_token(refresh_token))).one_or_none()
    if stored is not None:
        revoke_refresh_tokens(session, family_id=stored.family_id)
        record(session, "auth.logout", actor_user_id=stored.user_id, info=info)
        session.commit()


def change_password(session: Session, user: User, *, current_password: str, new_password: str,
                    info: RequestInfo) -> Tokens:
    """Change the password and log out EVERY other session of this user (they may have been the attacker)."""
    if not verify_password(user.password_hash, current_password):
        record(session, "auth.change_password", outcome="failure", actor_user_id=user.id, info=info)
        session.commit()
        raise AppError("The current password is incorrect.")
    check_password_strength(new_password, user.email)

    user.password_hash = hash_password(new_password)
    user.token_version += 1  # every access token issued before this moment stops working
    revoke_refresh_tokens(session, user_id=user.id)
    record(session, "auth.change_password", actor_user_id=user.id, info=info)
    tokens = issue_tokens(session, user)  # this browser stays logged in with fresh tokens
    session.commit()
    return tokens


# ---------- Who is this token for? (every request) ----------

def user_from_access_token(session: Session, token: str) -> User:
    """The user a valid access token belongs to, IF they are still allowed in. Raises InvalidSession otherwise."""
    claims = decode_access_token(token)
    user = session.get(User, claims.user_id)
    if user is None or not user.is_active or user.token_version != claims.token_version:
        raise InvalidSession(SIGN_IN_AGAIN)
    return user


def count_users(session: Session, role: str | None = None) -> int:
    query = select(func.count()).select_from(User)
    return session.scalar(query.where(User.role == role) if role else query)
