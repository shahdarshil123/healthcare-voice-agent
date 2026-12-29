"""Admin-only endpoints. Every endpoint here takes an AdminUser, so only admins get in (403 for everyone else).

Admins can also use every staff endpoint (/api/staff). Here: user accounts and the audit log.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select

from app import auth, users
from app.api.auth import UserOut
from app.api.deps import AdminUser, Database
from app.api.schemas import Page
from app.audit import request_info
from app.models import AuditEvent, User
from app.security import utc_now

router = APIRouter(prefix="/api/admin", tags=["admin"])


class AuditEventOut(BaseModel):
    id: int
    occurred_at: datetime
    actor_user_id: int | None
    action: str
    outcome: str
    target_type: str | None
    target_id: str | None
    ip_address: str | None
    request_id: str | None
    details: dict[str, Any]


@router.get("/audit-log")
def audit_log(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # one per query parameter
    _admin: AdminUser,
    db: Database,
    action: str | None = None,
    actor_user_id: int | None = None,
    outcome: Literal["success", "failure"] | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[AuditEventOut]:
    """The newest events first. Filter by action (e.g. auth.login), by who did it, or by outcome."""
    query = select(AuditEvent)
    if action:
        query = query.where(AuditEvent.action == action)
    if actor_user_id is not None:
        query = query.where(AuditEvent.actor_user_id == actor_user_id)
    if outcome:
        query = query.where(AuditEvent.outcome == outcome)

    total = db.scalar(select(func.count()).select_from(query.subquery()))
    events = db.scalars(query.order_by(AuditEvent.id.desc()).limit(limit).offset(offset)).all()
    return Page[AuditEventOut](items=[AuditEventOut.model_validate(event, from_attributes=True) for event in events],
                               total=total, limit=limit, offset=offset)


# ---------- User accounts ----------

UserIdPath = Annotated[int, Path(ge=1)]


class UserAdminOut(UserOut):
    """What admins see about an account: the user, plus its status."""

    is_active: bool
    locked: bool
    last_login_at: datetime | None
    created_at: datetime

    @classmethod
    def of(cls, user: User) -> "UserAdminOut":
        return cls(id=user.id, email=user.email, full_name=user.full_name, role=user.role,
                   patient_id=user.patient_id, is_active=user.is_active,
                   locked=bool(user.locked_until and user.locked_until > utc_now()),
                   last_login_at=user.last_login_at, created_at=user.created_at)


class NewStaffAccount(BaseModel):
    """Staff and admin accounts are created here (patients sign up themselves)."""

    email: EmailStr
    full_name: str = Field(min_length=2, max_length=200)
    role: Literal["staff", "admin"]
    password: str = Field(min_length=auth.MIN_PASSWORD_LENGTH, max_length=auth.MAX_PASSWORD_LENGTH,
                          description="A first password: tell it to the person, who should change it.")


class UserChanges(BaseModel):
    is_active: bool | None = None
    role: Literal["staff", "admin"] | None = None
    full_name: str | None = Field(default=None, min_length=2, max_length=200)


@router.get("/users")
def list_users(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # one per query parameter
    _admin: AdminUser,
    db: Database,
    q: Annotated[str | None, Query(max_length=80)] = None,
    role: Literal["patient", "staff", "admin"] | None = None,
    active: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[UserAdminOut]:
    """Search accounts by email, name or patient ID."""
    found, total = users.search_users(db, text=q, role=role, active=active, limit=limit, offset=offset)
    return Page[UserAdminOut](items=[UserAdminOut.of(user) for user in found], total=total, limit=limit,
                              offset=offset)


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_staff_account(body: NewStaffAccount, admin: AdminUser, request: Request, db: Database) -> UserAdminOut:
    user = auth.create_user(db, email=body.email, password=body.password, full_name=body.full_name,
                            role=body.role, actor_user_id=admin.id, info=request_info(request))
    db.commit()
    return UserAdminOut.of(user)


@router.patch("/users/{user_id}")
def update_user(user_id: UserIdPath, body: UserChanges, admin: AdminUser, request: Request,
                db: Database) -> UserAdminOut:
    """Enable or disable an account (disabling logs it out everywhere at once), change staff <-> admin, or rename."""
    user = users.update_user(db, admin, user_id, is_active=body.is_active, role=body.role,
                             full_name=body.full_name, info=request_info(request))
    db.commit()
    return UserAdminOut.of(user)


@router.post("/users/{user_id}/unlock")
def unlock_user(user_id: UserIdPath, admin: AdminUser, request: Request, db: Database) -> UserAdminOut:
    """End a lockout early, after checking with the person (e.g. by phone)."""
    user = users.unlock_user(db, admin, user_id, info=request_info(request))
    db.commit()
    return UserAdminOut.of(user)
