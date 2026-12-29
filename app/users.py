"""Admins managing accounts: list, create staff and admins, enable/disable, change role, unlock.

Safety rules (checked here, so no endpoint can skip them):
- an admin can't disable or demote THEMSELVES (they could lock everyone out by accident);
- there must always be at least one active admin;
- a patient account stays a patient account (its role is tied to its patient record), and staff/admin accounts
  can't become patients.
Disabling an account takes effect IMMEDIATELY: its token_version goes up (every access token stops working) and its
refresh tokens are revoked.
"""

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.audit import RequestInfo, record
from app.auth import revoke_refresh_tokens
from app.errors import AppError, Conflict
from app.models import User


class UserNotFound(AppError):
    status_code = 404
    code = "user_not_found"


class NotAllowedOnSelf(AppError):
    status_code = 409
    code = "not_allowed_on_self"


def search_users(session: Session, *, text: str | None = None, role: str | None = None,
                 active: bool | None = None, limit: int = 50, offset: int = 0) -> tuple[list[User], int]:
    query = select(User)
    if text:
        like = f"%{text.strip()}%"
        query = query.where(or_(User.email.ilike(like), User.full_name.ilike(like), User.patient_id.ilike(like)))
    if role:
        query = query.where(User.role == role)
    if active is not None:
        query = query.where(User.is_active == active)
    total = session.scalar(select(func.count()).select_from(query.subquery()))  # pylint: disable=not-callable
    return list(session.scalars(query.order_by(User.id).limit(limit).offset(offset))), total


def get_user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise UserNotFound(f"There is no user #{user_id}.")
    return user


def active_admins(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(User).where(  # pylint: disable=not-callable
        User.role == "admin", User.is_active))


def update_user(session: Session, admin: User, user_id: int, *, is_active: bool | None = None,
                role: str | None = None, full_name: str | None = None, info: RequestInfo | None = None) -> User:
    """Change an account. The caller commits."""
    user = get_user(session, user_id)
    changes = {}

    if role is not None and role != user.role:
        if "patient" in (role, user.role):
            raise Conflict("Patient accounts are tied to a patient record: their role can't be changed.")
        if user.id == admin.id:
            raise NotAllowedOnSelf("You can't change your own role. Ask another admin.")
        if user.role == "admin" and user.is_active and active_admins(session) <= 1:
            raise Conflict("This is the last active admin: make someone else an admin first.")
        changes["role"] = (user.role, role)
        user.role = role
        user.token_version += 1  # the old role is inside existing tokens: make them stop working

    if is_active is not None and is_active != user.is_active:
        if user.id == admin.id:
            raise NotAllowedOnSelf("You can't disable your own account.")
        if not is_active and user.role == "admin" and active_admins(session) <= 1:
            raise Conflict("This is the last active admin: make someone else an admin first.")
        changes["is_active"] = (user.is_active, is_active)
        user.is_active = is_active
        if not is_active:  # logged out everywhere, at once
            user.token_version += 1
            revoke_refresh_tokens(session, user_id=user.id)

    if full_name is not None and full_name.strip() != user.full_name:
        changes["full_name"] = True  # the fact it changed, not the names
        user.full_name = full_name.strip()

    if changes:
        record(session, "user.update", actor_user_id=admin.id, target_type="user", target_id=user.id, info=info,
               **{field: list(value) if isinstance(value, tuple) else value for field, value in changes.items()})
    session.flush()
    return user


def unlock_user(session: Session, admin: User, user_id: int, *, info: RequestInfo | None = None) -> User:
    """End a lockout early (after checking with the person, e.g. by phone). The caller commits."""
    user = get_user(session, user_id)
    user.locked_until = None
    user.failed_login_attempts = 0
    record(session, "user.unlock", actor_user_id=admin.id, target_type="user", target_id=user.id, info=info)
    session.flush()
    return user
