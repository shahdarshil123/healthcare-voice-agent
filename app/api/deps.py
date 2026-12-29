"""Who is logged in, and are they allowed? Reusable checks (FastAPI "dependencies") for every protected endpoint.

RBAC (role-based access control): each account has ONE role, and each endpoint says which roles may use it.

    @router.get("/api/admin/audit-log")
    def audit_log(admin: AdminUser): ...        # 401 if not logged in, 403 if logged in but not an admin

    patient  - their own profile and appointments (and their child's, under 18)
    staff    - the clinic's schedule and all appointments
    admin    - everything staff can do, plus user accounts and the audit log

FastAPI runs the dependency BEFORE the endpoint, so a forgotten "if user.role == ..." inside an endpoint can't
open a hole: an endpoint without one of these types simply has no logged-in user to work with.
"""

import logging
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.auth import user_from_access_token
from app.database import get_db
from app.errors import Forbidden, NotAuthenticated
from app.models import User
from app.security import InvalidSession

logger = logging.getLogger("carevoice.access")

# Reads "Authorization: Bearer <token>". auto_error=False: we return our own 401 in our own error format.
# It also adds the "Authorize" button to /docs, where you can paste a token to try protected endpoints.
bearer = HTTPBearer(auto_error=False)

Database = Annotated[Session, Depends(get_db)]


def get_current_user(db: Database,
                     credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    if credentials is None:
        raise NotAuthenticated("Please sign in.", headers={"WWW-Authenticate": "Bearer"})
    try:
        return user_from_access_token(db, credentials.credentials)
    except InvalidSession as error:
        raise NotAuthenticated(str(error), headers={"WWW-Authenticate": "Bearer"}) from error


def get_optional_user(db: Database,
                      credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User | None:
    """For endpoints open to everyone that do more for signed-in users (the assistant).

    No token: None (a visitor). A token that's expired or revoked: 401, so the web page renews it and retries,
    rather than quietly treating a signed-in patient as a stranger.
    """
    if credentials is None:
        return None
    return get_current_user(db, credentials)


def require_role(*roles: str):
    """A dependency that lets only these roles through."""

    def check_role(user: Annotated[User, Depends(get_current_user)]) -> User:
        if user.role not in roles:
            logger.warning("forbidden: user %s (%s) needs one of %s", user.id, user.role, roles)
            raise Forbidden("You don't have permission to do this.")
        return user

    return check_role


# Use these as endpoint parameter types:
CurrentUser = Annotated[User, Depends(get_current_user)]  # any logged-in user
OptionalUser = Annotated[User | None, Depends(get_optional_user)]  # a logged-in user, or None for a visitor
PatientUser = Annotated[User, Depends(require_role("patient"))]
StaffUser = Annotated[User, Depends(require_role("staff", "admin"))]  # admins can do everything staff can
AdminUser = Annotated[User, Depends(require_role("admin"))]
