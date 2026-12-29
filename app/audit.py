"""The audit log: a permanent record of security-relevant actions (who, what, when, from where, did it work).

Examples: a login (successful or not), an account being locked, a password change, a booking, a cancellation,
an admin disabling a user. The table is append-only (enforced by a PostgreSQL trigger, see migration 0002).

Never put passwords, tokens, or medical details in "details": the log is read by staff, and kept for a long time.
"""

from dataclasses import dataclass

from fastapi import Request
from sqlalchemy.orm import Session

from app.models import AuditEvent


@dataclass(frozen=True)
class RequestInfo:
    """Where a request came from, for the audit log. Services receive this instead of the whole HTTP request."""

    ip_address: str | None = None
    request_id: str | None = None


def request_info(request: Request) -> RequestInfo:
    return RequestInfo(ip_address=request.client.host if request.client else None,
                       request_id=getattr(request.state, "request_id", None))


def record(session: Session, action: str, *, outcome: str = "success", actor_user_id: int | None = None,
           target_type: str | None = None, target_id: str | int | None = None,
           info: RequestInfo | None = None, **details) -> None:
    """Add one audit event to the session. It is saved when the session commits, together with the action itself,
    so an action and its audit line are saved together or not at all."""
    info = info or RequestInfo()
    session.add(AuditEvent(
        action=action,
        outcome=outcome,
        actor_user_id=actor_user_id,
        target_type=target_type,
        target_id=None if target_id is None else str(target_id),
        ip_address=info.ip_address,
        request_id=info.request_id,
        details=details,
    ))
