"""Development-only endpoints. app/main.py attaches this router ONLY when CAREVOICE_ENVIRONMENT=development.

/api/dev/sign-in is the temporary sign-in for the MCP tools (patient ID + date of birth). Part B replaces it
with real accounts and passwords.
"""

from datetime import date

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.appointments import AuthenticationFailed, start_session
from app.assistant import UNAVAILABLE_MESSAGE
from app.availability_lookup import current_time
from app.database import session_factory
from app.sessions import SESSION_MINUTES

router = APIRouter(prefix="/api/dev", tags=["development only"])


class SignInRequest(BaseModel):
    """One of the FICTIONAL patients in data/synthetic/patients.json."""

    patient_id: str = Field(pattern=r"^P-\d{4}$")
    date_of_birth: date


@router.post("/sign-in")
def dev_sign_in(request: SignInRequest):
    """Sign in as a fictional patient and get a short-lived session token for the MCP tools.

    Send it with every tool call as the header "Authorization: Bearer <token>".
    """
    try:
        with session_factory() as session:
            token = start_session(session, request.patient_id, request.date_of_birth, current_time())
    except AuthenticationFailed as error:
        raise HTTPException(status_code=401, detail=str(error)) from error
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail=UNAVAILABLE_MESSAGE) from error
    return {"token": token, "token_type": "Bearer", "expires_in_minutes": SESSION_MINUTES}
