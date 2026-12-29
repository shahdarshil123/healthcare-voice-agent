"""Admin-only endpoints. Every endpoint here takes an AdminUser, so only admins get in (403 for everyone else).

Part B: the audit log. Part D adds user management, the dashboard numbers, and the clinic's schedule.
"""

from datetime import datetime
from typing import Annotated, Any, Generic, Literal, TypeVar

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import AdminUser, Database
from app.models import AuditEvent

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


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """One page of a long list. The frontend shows items, and uses total to draw the page buttons."""

    items: list[T]
    total: int
    limit: int
    offset: int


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
