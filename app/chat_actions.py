"""Changes the chat assistant has PREPARED, waiting for the user to confirm them (Phase 6.4).

The assistant may only PROPOSE a booking, a move, or a cancellation (tools in app/agent_tools.py). Each proposal
is stored here, on the server, as this conversation's one "pending action". Nothing changes until the USER
confirms it, in one of two ways, both checked by the server and never by the language model:

- pressing Confirm on the card the chat shows (POST /api/chat/actions/{action_id}/confirm), or
- answering with a plain "yes" (is_yes() below): the server sees the "yes" BEFORE the model does, and confirms.

The change itself is made by the same code as the website (app/proposals.py, app/appointments.py), which checks
every rule again, writes the audit log, and has the database's final say on double bookings.
The reply after a confirmation is written by this code, not the model, so it can't misreport what happened.
"""

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy.orm import Session

from app.appointments import AppointmentError, actor_for_user, cancel_appointment, cancellation_terms
from app.audit import RequestInfo
from app.clinic_info import describe_appointment
from app.models import User
from app.proposals import PROPOSAL_MINUTES, confirm_booking

Kind = Literal["book", "reschedule", "cancel"]


@dataclass
class PendingAction:  # pylint: disable=too-many-instance-attributes  # each field is one detail of the change
    """A change the assistant prepared, shown to the user, and not made yet."""

    action_id: str
    kind: Kind
    summary: str  # written by the code from the checked details (never by the model): what Confirm will do
    expires_at: datetime
    proposal_id: str | None = None  # for book and reschedule: the saved proposal (app/proposals.py)
    appointment_id: str | None = None  # for cancel
    fee_usd: int = 0  # the late fee the user was shown (cancel and reschedule)
    patient_id: str | None = None

    def public(self) -> dict:
        """What the chat page shows on the card."""
        return {"action_id": self.action_id, "kind": self.kind, "summary": self.summary, "fee_usd": self.fee_usd,
                "expires_at": self.expires_at.isoformat(timespec="minutes")}


# One pending action per conversation, kept per signed-in user: (user ID, conversation ID) -> action.
# In memory, like the conversations themselves (app/conversations.py): a restart forgets both.
_pending: dict[tuple[int, str], PendingAction] = {}


def cancel_summary(appointment: dict, fee_usd: int) -> str:
    """What cancelling will do and cost, from describe_appointment()'s details."""
    cost = (f"a ${fee_usd} late fee, because it starts in less than 24 hours" if fee_usd
            else "free, because it is more than 24 hours away")
    return (f"Cancel appointment {appointment['appointment_id']}: {appointment['appointment_type'].replace('_', ' ')}"
            f" with {appointment['doctor_name']} on {appointment['when']}, for patient {appointment['patient_id']}."
            f" Cancelling now is {cost}.")


def new_action(kind: Kind, summary: str, now: datetime, **details) -> PendingAction:
    return PendingAction(action_id=f"act-{secrets.token_urlsafe(12)}", kind=kind, summary=summary,
                         expires_at=now + timedelta(minutes=PROPOSAL_MINUTES), **details)


def save(user_id: int, conversation_id: str, action: PendingAction) -> None:
    """Make this the conversation's pending action (it replaces an earlier one: only the latest can be confirmed)."""
    _pending[(user_id, conversation_id)] = action


def pending(user_id: int, conversation_id: str, now: datetime) -> PendingAction | None:
    action = _pending.get((user_id, conversation_id))
    if action is not None and now >= action.expires_at:
        del _pending[(user_id, conversation_id)]
        return None
    return action


def discard(user_id: int, conversation_id: str) -> None:
    _pending.pop((user_id, conversation_id), None)


# ---------- Reading a typed (or spoken) answer: only short, unmistakable replies count ----------

YES_STARTS = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "correct", "please"}
YES_WORDS = YES_STARTS | {"do", "it", "go", "ahead", "that's", "right", "thanks", "thank", "you", "fine", "sounds",
                          "good", "great", "perfect", "that", "is"}
# "Yes, cancel it" confirms a cancellation, but "OK cancel it" about a booking may mean "forget it": so the action's
# own verb counts only for that kind of action.
VERBS = {"book": {"book", "booking"}, "reschedule": {"move", "reschedule", "change"}, "cancel": {"cancel"}}
NO_PHRASES = {"no", "nope", "no thanks", "no thank you", "not now", "never mind", "nevermind", "don't",
              "dont", "do not", "don't do it", "stop", "no don't"}
MAX_ANSWER_WORDS = 6


def words_of(text: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", text.lower().replace("’", "'")).split()


def is_yes(text: str, kind: Kind | None = None) -> bool:
    """A plain yes, like "Yes", "yes please", "OK, book it". Anything with more in it ("yes but at 10") is not."""
    words, allowed = words_of(text), YES_WORDS | VERBS.get(kind or "", set())
    return (0 < len(words) <= MAX_ANSWER_WORDS and words[0] in YES_STARTS
            and all(word in allowed for word in words))


def is_no(text: str) -> bool:
    return " ".join(words_of(text)) in NO_PHRASES


# ---------- Confirming: the server makes the change ----------

@dataclass(frozen=True)
class Outcome:
    reply: str
    done: bool  # True if the change was made
    still_pending: PendingAction | None = None  # e.g. the fee changed: asked again, with the new terms


def confirm(session: Session, user: User, conversation_id: str, *, action_id: str | None, now: datetime,
            info: RequestInfo | None = None) -> Outcome:
    """Make the pending change (action_id None: whichever is pending, for a typed "yes"). The caller commits."""
    action = pending(user.id, conversation_id, now)
    if action is None or (action_id is not None and action.action_id != action_id):
        return Outcome("There's nothing waiting for your confirmation (it may have expired after "
                       f"{PROPOSAL_MINUTES} minutes). Nothing was changed. Tell me again what you'd like.", False)
    discard(user.id, conversation_id)
    try:
        if action.kind == "cancel":
            return confirm_cancellation(session, user, conversation_id, action, now, info)
        return confirm_proposal(session, user, action, now, info)
    except AppointmentError as error:
        return Outcome(f"I couldn't do that: {error} Nothing was changed.", False)


def confirm_cancellation(session: Session, user: User, conversation_id: str,  # pylint: disable=too-many-positional-arguments
                         action: PendingAction, now: datetime, info: RequestInfo | None) -> Outcome:
    assert action.appointment_id is not None
    actor = actor_for_user(user)
    terms = cancellation_terms(session, actor, action.appointment_id, now)
    if terms.fee_usd != action.fee_usd:  # e.g. it is now less than 24 hours away: ask again, honestly
        changed = new_action("cancel", cancel_summary(describe_appointment(terms.appointment), terms.fee_usd), now,
                             appointment_id=action.appointment_id, fee_usd=terms.fee_usd,
                             patient_id=action.patient_id)
        save(user.id, conversation_id, changed)
        return Outcome(f"Nothing was cancelled yet: the cost has changed to ${terms.fee_usd}. "
                       "Do you still want to cancel?", False, changed)
    cancellation = cancel_appointment(session, actor, action.appointment_id, now, info=info)
    fee = f" A late fee of ${cancellation.fee_usd} applies." if cancellation.fee_usd else " There is no fee."
    return Outcome(f"Done: appointment {cancellation.appointment.id} is cancelled.{fee}", True)


def confirm_proposal(session: Session, user: User, action: PendingAction, now: datetime,
                     info: RequestInfo | None) -> Outcome:
    """A booking or a move: book exactly the saved proposal (app/proposals.py checks every rule again)."""
    assert action.proposal_id is not None
    result = confirm_booking(session, actor_for_user(user), action.proposal_id, now, info=info)
    booked = describe_appointment(result.appointment)
    what = (f"{booked['appointment_type'].replace('_', ' ')} with {booked['doctor_name']} on {booked['when']}"
            f" (appointment {booked['appointment_id']})")
    if result.replaced is not None:
        fee = f" A late fee of ${result.late_fee_usd} applies." if result.late_fee_usd else ""
        return Outcome(f"Done: appointment {result.replaced.id} is moved. Your new appointment: {what}.{fee}", True)
    return Outcome(f"Done: you're booked for {what}. You can see it on the \"My appointments\" page.", True)


def decline(user: User, conversation_id: str, now: datetime) -> Outcome:
    had = pending(user.id, conversation_id, now) is not None
    discard(user.id, conversation_id)
    return Outcome("OK, I haven't changed anything." if had else "OK.", False)
