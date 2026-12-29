"""A patient's own record: viewing it, and changing the details a patient is allowed to change.

A patient may change how to CONTACT them (phone, contact email, preferred language) and their insurance.
They may NOT change their name or date of birth: those identify them (registration checks the date of birth), so
only hospital staff may correct them.

The contact email is not the login email: the login email belongs to the account (app/auth.py).
The database still only accepts FICTIONAL phone numbers and emails (see the guardrail in app/models.py).
"""

import re

from sqlalchemy.orm import Session

from app.appointments import Actor
from app.audit import RequestInfo, record
from app.clinic import CLINIC
from app.errors import AppError
from app.models import Patient

ACCEPTED_INSURANCE = CLINIC["policies"]["accepted_insurance"]
SYNTHETIC_PHONE = re.compile(r"^\(\d{3}\) 555-01\d{2}$")
EDITABLE_FIELDS = ("phone", "email", "preferred_language", "insurance_plan", "insurance_member_id")


class InvalidProfile(AppError):
    status_code = 422
    code = "invalid_profile"


def get_own_patient(session: Session, actor: Actor) -> Patient:
    patient = session.get(Patient, actor.patient_id)
    assert patient is not None  # guaranteed by the users -> patients foreign key
    return patient


def check_changes(changes: dict) -> None:
    """Friendly messages for what the database would reject anyway, and the clinic's insurance list."""
    if "phone" in changes and not SYNTHETIC_PHONE.match(changes["phone"] or ""):
        raise InvalidProfile("This demo only stores fictional phone numbers, like (503) 555-0123.")
    if "email" in changes and not (changes["email"] or "").lower().endswith("@example.com"):
        raise InvalidProfile("This demo only stores fictional emails ending in @example.com.")
    if changes.get("insurance_plan") is not None and changes["insurance_plan"] not in ACCEPTED_INSURANCE:
        raise InvalidProfile(f"The hospital accepts: {', '.join(ACCEPTED_INSURANCE)}. "
                             "Leave the plan empty to pay yourself (self-pay patients get a discount).")
    if "insurance_plan" in changes and changes["insurance_plan"] is None:
        changes.setdefault("insurance_member_id", None)  # no plan means no member ID either


def update_own_profile(session: Session, actor: Actor, changes: dict, *, info: RequestInfo | None = None) -> Patient:
    """Apply the given changes (only fields in EDITABLE_FIELDS). The caller commits.

    The audit log records WHICH fields changed, never their values (they are personal details).
    """
    unknown = set(changes) - set(EDITABLE_FIELDS)
    if unknown:
        raise InvalidProfile(f"These details can't be changed here: {', '.join(sorted(unknown))}. "
                             "Please contact the front desk.")
    check_changes(changes)
    patient = get_own_patient(session, actor)
    changed = sorted(field for field, value in changes.items() if getattr(patient, field) != value)
    for field in changed:
        setattr(patient, field, changes[field].lower() if field == "email" else changes[field])
    if changed:
        record(session, "patient.update_profile", actor_user_id=actor.user_id, target_type="patient",
               target_id=patient.id, info=info, fields=changed)
    session.flush()
    return patient
