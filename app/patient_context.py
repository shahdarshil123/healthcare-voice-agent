"""What the assistant may know about the person it's talking to: a short summary of their OWN patient record.

For a signed-in patient this is: their name and patient ID, their children (under 18), their upcoming and recent
appointments (and their children's), and the contact and insurance details on file. The assistant gets it as plain
sentences, like the other lookups, and can then answer "When is my next appointment?" or "Which insurance do you
have for me?".

Safety:
- WHO the patient is comes only from the server-checked login (actor_for_user), never from the conversation.
  Nothing a user types can make this summary show another patient's record.
- It's read-only: nothing here changes the record.
- It's built from the same services as the patient portal, so it shows exactly what the portal would show.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from app.appointments import (HOSPITAL_TIME_ZONE, Actor, actor_for_user, age_on, cancellation_terms, dependents_of,
                              list_appointments)
from app.clinic_info import describe_appointment
from app.models import Appointment, Patient, User
from app.patients import ACCEPTED_INSURANCE, get_own_patient

UPCOMING_LIMIT = 10  # more than anyone has (the booking limit is 3 each), but keeps the prompt bounded
RECENT_LIMIT = 3


def name_of(patient: Patient) -> str:
    return f"{patient.first_name} {patient.last_name}"


def appointment_sentence(appointment: Appointment, names: dict[str, str], me: str) -> str:
    """One appointment as a sentence, e.g. "A-0001: Monday 02 November 2026, 10:00, follow up with ..."."""
    facts = describe_appointment(appointment)
    who = "" if appointment.patient_id == me else f" (for {names[appointment.patient_id]})"
    sentence = (f"{facts['appointment_id']}{who}: {facts['when']}, {facts['appointment_type'].replace('_', ' ')} "
                f"with {facts['doctor_name']} ({facts['department']}), {facts['duration_minutes']} minutes, "
                f"{facts['mode'].replace('_', ' ')}, status {facts['status'].replace('_', ' ')}")
    if appointment.cancellation_fee_usd:
        sentence += f", late cancellation fee ${appointment.cancellation_fee_usd}"
    return sentence + "."


def change_terms(session: Session, actor: Actor, appointment: Appointment, now: datetime) -> str:
    """What cancelling or moving it NOW would cost, worked out by the booking rules (the model never calculates it)."""
    terms = cancellation_terms(session, actor, appointment.id, now)
    if terms.late:
        return (f" Cancelling it, or moving it to ANY other time (even next week), costs a ${terms.fee_usd} late fee "
                f"if done now, because this appointment starts in less than {terms.notice_hours} hours.")
    return (f" Cancelling it, or moving it to any other time, is free if done now, because this appointment is more "
            f"than {terms.notice_hours} hours away.")


def appointment_facts(session: Session, actor: Actor, now: datetime, names: dict[str, str]) -> list[str]:
    """Their (and their children's) upcoming, cancelled-future and recent past appointments, as sentences."""
    def describe(appointment: Appointment) -> str:
        return "- " + appointment_sentence(appointment, names, actor.patient_id)

    future, _ = list_appointments(session, actor, now, when="upcoming", limit=UPCOMING_LIMIT)
    upcoming = [a for a in future if a.status == "booked"]
    cancelled = [a for a in future if a.status != "booked"]  # cancelled, but would have been in the future

    if upcoming:
        count = f"exactly {len(upcoming)} upcoming appointment{'s' if len(upcoming) > 1 else ''}"
        facts = [f"They have {count} (there are no others), soonest first:"]
        facts += [describe(a) + change_terms(session, actor, a, now) for a in upcoming]
        facts.append("They can cancel or move appointments on the patient portal's \"My appointments\" page, "
                     "or by calling the appointments line.")
    else:
        facts = ["They have no upcoming appointments."]
    if cancelled:
        facts.append("Future appointments they CANCELLED (no longer happening):")
        facts += [describe(a) for a in cancelled]

    recent, _ = list_appointments(session, actor, now, when="past", limit=RECENT_LIMIT)
    if recent:
        facts.append("Their most recent PAST appointments (already in the past, not upcoming), latest first:")
        facts += [describe(a) for a in recent]
    return facts


def patient_facts(session: Session, user: User | None, now: datetime) -> list[str]:
    """The signed-in patient's own record as sentences. Empty for visitors who aren't signed in, and for staff."""
    if user is None or user.role != "patient" or user.patient_id is None:
        return []
    actor = actor_for_user(user)
    me = get_own_patient(session, actor)
    children = dependents_of(session, actor, now)
    local_now = now.astimezone(HOSPITAL_TIME_ZONE)

    facts = [f"Today is {local_now:%A %d %B %Y}, {local_now:%H:%M} hospital time.",
             f"The user is signed in as {name_of(me)}, patient ID {me.id}, born {me.date_of_birth:%d %B %Y}."]
    if children:
        facts.append("Their children (under 18), whose appointments they also manage: " + "; ".join(
            f"{name_of(child)}, patient ID {child.id}, age {age_on(child.date_of_birth, local_now.date())}"
            for child in children) + ".")
    else:
        facts.append("They have no children under 18 on file.")

    names = {me.id: name_of(me)} | {child.id: name_of(child) for child in children}
    facts += appointment_facts(session, actor, now, names)

    insurance = (f"insurance plan {me.insurance_plan} (member ID {me.insurance_member_id}), "
                 f"{'accepted' if me.insurance_plan in ACCEPTED_INSURANCE else 'NOT accepted'} by the hospital"
                 if me.insurance_plan else "no insurance plan (self-pay)")
    facts.append(f"On file: phone {me.phone}, email {me.email}, preferred language {me.preferred_language}, "
                 f"{insurance}.")
    return facts
