"""Reading a booking request as STRUCTURED data (Phases 6.3 and 6.4).

Each time a signed-in patient writes about appointments, the language model answers ONE narrow question: "Has
the patient now chosen a specific booking, move, or cancellation? If so, which?" Its answer must be JSON that
matches INTENT_SCHEMA: Ollama enforces the schema while the model writes, so the doctor can only be a real doctor
ID, the appointment type a real type, and so on. The code then checks every detail again, and prepares the change
(app/agent_tools.py: propose_booking, ...), which the USER must still confirm (app/chat_actions.py).

Why not let the model call a "propose" tool itself? Measured: this small model often SAID "I've prepared your
booking" without calling the tool, so nothing was prepared. Filling in a form is much more reliable for it than
deciding on its own to call a tool.
"""

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.availability_lookup import TYPES_BY_DEPARTMENT
from app.clinic import CLINIC
from app.doctors import DEPARTMENT_NAMES
from app.llm import LLMError, chat

logger = logging.getLogger("carevoice.agent")

DOCTOR_IDS = [doctor["id"] for doctor in CLINIC["doctors"]]
TYPES = sorted({kind for kinds in TYPES_BY_DEPARTMENT.values() for kind in kinds})
EARLIER_TURNS = 6  # the last few messages are enough to know which doctor, day and time were discussed

INTENT_SCHEMA = {
    "type": "object",
    "properties": {
        "emergency": {"type": "boolean",
                      "description": "The patient describes a medical emergency or urgent symptoms (anyone's)"},
        "action": {"type": "string", "enum": ["none", "book", "reschedule", "cancel"]},
        "doctor_id": {"type": "string", "enum": ["", *DOCTOR_IDS]},
        "appointment_type": {"type": "string", "enum": ["", *TYPES]},
        "date": {"type": "string", "description": "YYYY-MM-DD, or empty"},
        "time": {"type": "string", "description": "HH:MM (24-hour), or empty"},
        "appointment_id": {"type": "string", "description": "For reschedule or cancel, e.g. A-1003; else empty"},
        "for_patient_id": {"type": "string", "description": "Only for a child's appointment, e.g. P-1004"},
    },
    "required": ["emergency", "action", "doctor_id", "appointment_type", "date", "time", "appointment_id",
                 "for_patient_id"],
}

# pylint: disable=line-too-long
INSTRUCTIONS = """You read a conversation between a hospital's assistant and a signed-in patient. Decide whether the patient's LAST message asks to book, move, or cancel ONE specific appointment, and fill in the form.

- book: they want a NEW appointment, the conversation makes clear which doctor and which appointment type, AND they have chosen one specific start time (for example "10:00 please", "the 9:15 one", or "yes" to the assistant offering one specific time).
- reschedule: they want to move one of their booked appointments (listed under "Their appointments") to one specific new date and time.
- cancel: they want to cancel one specific booked appointment.
- none: anything else, for example a question, asking which times are free, not having picked a time yet, an unclear choice, or a medical emergency. When in doubt, choose none.

Set emergency to true if the last message describes a medical emergency or urgent symptoms (the patient's or anyone else's), whatever else it asks.

Use only the doctors, appointment types, appointment IDs, and dates given below. Take dates from the calendar. Leave every field you don't need empty ("")."""
# pylint: enable=line-too-long


@dataclass(frozen=True)
class Intent:
    action: str  # book | reschedule | cancel
    tool: str  # the propose tool that prepares it
    arguments: dict


def doctors_table() -> str:
    return "\n".join(
        f"- {d['id']}: {d['name']} ({DEPARTMENT_NAMES[d['department_id']]}), appointment types: "
        f"{', '.join(sorted(TYPES_BY_DEPARTMENT[d['department_id']]))}" for d in CLINIC["doctors"])


def read_intent(history: list[dict], text: str, facts: list[str], today: date) -> tuple[Intent | None, dict]:
    """What the patient's message asks to prepare, or None (nothing specific, or the model is unavailable).

    Also returns the filled-in form as the model wrote it, for the log.
    """
    turns = [f"{m['role'].upper()}: {m['content']}" for m in history[-EARLIER_TURNS:]] + [f"PATIENT: {text}"]
    calendar = "\n".join(f"  {today + timedelta(days=n):%A %d %B = %Y-%m-%d}" for n in range(0, 15))
    information = (f"Today and the coming days:\n{calendar}\n\nDoctors:\n{doctors_table()}\n\n"
                   "Their appointments, and other facts:\n" + "\n".join(f"- {fact}" for fact in facts))
    message = {"role": "user", "content": f"{information}\n\nThe conversation:\n" + "\n".join(turns)}
    try:
        result = chat([message], system_prompt=INSTRUCTIONS, json_schema=INTENT_SCHEMA)
        form = json.loads(result["reply"])
    except (LLMError, ValueError) as error:
        logger.warning(json.dumps({"event": "intent_failed", "reason": str(error)}))
        return None, {}
    return intent_from(form), form


def intent_from(form: dict) -> Intent | None:
    """Turn the filled-in form into a propose tool call, if it's complete and well-formed (checked by the code)."""
    action = form.get("action")
    if form.get("emergency") is not False:  # an emergency (or a form without the answer): prepare nothing
        return None
    starts_at = None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", form.get("date", "")) and re.fullmatch(r"\d{1,2}:\d{2}",
                                                                                   form.get("time", "")):
        try:
            starts_at = datetime.fromisoformat(f"{form['date']}T{form['time'].zfill(5)}").isoformat(timespec="minutes")
        except ValueError:
            starts_at = None
    for_patient = form.get("for_patient_id") if re.fullmatch(r"P-\d{4}", form.get("for_patient_id", "")) else None
    appointment_id = form.get("appointment_id", "")
    if action == "book" and form.get("doctor_id") and form.get("appointment_type") and starts_at:
        return Intent("book", "propose_booking", {
            "doctor_id": form["doctor_id"], "appointment_type": form["appointment_type"], "starts_at": starts_at,
            **({"patient_id": for_patient} if for_patient else {})})
    if action == "reschedule" and re.fullmatch(r"A-\d{4,}", appointment_id) and starts_at:
        return Intent("reschedule", "propose_reschedule", {"appointment_id": appointment_id, "starts_at": starts_at})
    if action == "cancel" and re.fullmatch(r"A-\d{4,}", appointment_id):
        return Intent("cancel", "propose_cancellation", {"appointment_id": appointment_id})
    return None
