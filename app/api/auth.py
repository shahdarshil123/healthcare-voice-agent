"""Login endpoints: /api/auth/register, /login, /refresh, /logout, /me, /change-password.

The ACCESS token goes in the JSON response: the frontend keeps it in memory (not localStorage, where any script
could steal it) and sends it as "Authorization: Bearer <token>".

The REFRESH token goes in a cookie that JavaScript can't read (HttpOnly), that is only sent to /api/auth
(path), and only from our own site (SameSite=Strict). After a page reload, the frontend calls /api/auth/refresh
and the browser sends the cookie by itself.
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Request, Response, status
from pydantic import BaseModel, EmailStr, Field

from app import auth
from app.api.deps import CurrentUser, Database
from app.audit import request_info
from app.config import settings
from app.errors import error_response
from app.models import User
from app.rate_limit import login_limiter, register_limiter

router = APIRouter(prefix="/api/auth", tags=["authentication"])

REFRESH_COOKIE = "carevoice_refresh"
RefreshCookie = Annotated[str | None, Cookie(alias=REFRESH_COOKIE)]


# ---------- Request and response shapes ----------

Password = Annotated[str, Field(min_length=auth.MIN_PASSWORD_LENGTH, max_length=auth.MAX_PASSWORD_LENGTH)]


class RegisterRequest(BaseModel):
    email: EmailStr
    password: Password
    patient_id: str = Field(pattern=r"^P-\d{4}$", description="From your appointment letter, e.g. P-1001.")
    date_of_birth: date


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=auth.MAX_PASSWORD_LENGTH)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=auth.MAX_PASSWORD_LENGTH)
    new_password: Password


class UserOut(BaseModel):
    """What the frontend may know about an account. Never the password hash or lockout details."""

    id: int
    email: str
    full_name: str
    role: str
    patient_id: str | None

    @classmethod
    def of(cls, user: User) -> "UserOut":
        return cls(id=user.id, email=user.email, full_name=user.full_name, role=user.role,
                   patient_id=user.patient_id)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds
    user: UserOut


# ---------- The refresh cookie ----------

def send_tokens(response: Response, tokens: auth.Tokens) -> TokenResponse:
    response.set_cookie(
        REFRESH_COOKIE, tokens.refresh_token,
        max_age=settings.refresh_token_days * 24 * 3600,
        httponly=True,  # JavaScript can't read it, so a malicious script can't steal it
        secure=settings.environment == "production",  # HTTPS only in production (local development is HTTP)
        samesite="strict",  # never sent with requests started by other websites
        path="/api/auth",  # only sent to the login endpoints, not with every request
    )
    response.headers["Cache-Control"] = "no-store"  # never cache a response containing a token
    return TokenResponse(access_token=tokens.access_token, expires_in=settings.access_token_minutes * 60,
                         user=UserOut.of(tokens.user))


def forget_refresh_cookie(response: Response) -> None:
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth", httponly=True, samesite="strict",
                           secure=settings.environment == "production")


# ---------- Endpoints ----------

@router.post("/register", status_code=status.HTTP_201_CREATED, dependencies=[Depends(register_limiter)])
def register(body: RegisterRequest, request: Request, response: Response, db: Database) -> TokenResponse:
    """Create a patient account. Your patient ID and date of birth prove you are that patient (checked once)."""
    tokens = auth.register_patient(db, email=body.email, password=body.password, patient_id=body.patient_id,
                                   date_of_birth=body.date_of_birth, info=request_info(request))
    return send_tokens(response, tokens)


@router.post("/login", dependencies=[Depends(login_limiter)])
def login(body: LoginRequest, request: Request, response: Response, db: Database) -> TokenResponse:
    tokens = auth.login(db, email=body.email, password=body.password, info=request_info(request))
    return send_tokens(response, tokens)


@router.post("/refresh", response_model=TokenResponse)  # the shape for /docs; an error is returned as-is
def refresh(request: Request, response: Response, db: Database,
            refresh_token: RefreshCookie = None) -> TokenResponse | Response:
    """A new access token, using the refresh cookie. Call it when the access token expires, or after a reload."""
    try:
        tokens = auth.refresh(db, refresh_token=refresh_token, info=request_info(request))
    except auth.InvalidRefreshToken as error:
        # Build the error response here (instead of raising), so the useless cookie can be deleted on it.
        failed = error_response(request, error.status_code, error.code, error.message)
        forget_refresh_cookie(failed)
        return failed
    return send_tokens(response, tokens)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Database, refresh_token: RefreshCookie = None) -> None:
    auth.logout(db, refresh_token=refresh_token, info=request_info(request))
    forget_refresh_cookie(response)


@router.get("/me")
def me(user: CurrentUser) -> UserOut:
    """The logged-in user. The frontend calls this to decide which pages to show."""
    return UserOut.of(user)


@router.post("/change-password")
def change_password(body: ChangePasswordRequest, user: CurrentUser, request: Request, response: Response,
                    db: Database) -> TokenResponse:
    """Change your password. Every OTHER device you're logged in on is logged out."""
    tokens = auth.change_password(db, user, current_password=body.current_password,
                                  new_password=body.new_password, info=request_info(request))
    return send_tokens(response, tokens)
