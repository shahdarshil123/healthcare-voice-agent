"""The assistant: answer a message from the hospital documents, the lookups and the language model.

This is the "service" behind /api/chat and /api/voice-chat (app/api/assistant.py). It knows nothing about
HTTP: it takes text and returns a result, and reports problems by raising ServiceUnavailable.
"""

import json
import logging
import time

from sqlalchemy.exc import SQLAlchemyError

from app.agent import run_agent
from app.agent_tools import ToolContext
from app.availability_lookup import look_up_availability
from app.config import settings
from app.conversations import get_history, save_turn
from app.database import session_factory
from app.departments import look_up_departments
from app.doctors import look_up_doctors
from app.errors import ServiceUnavailable
from app.knowledge import KnowledgeError, search
from app.llm import LLMError, add_documents_to_question, chat

logger = logging.getLogger("carevoice.answer")

UNAVAILABLE_MESSAGE = "The assistant is unavailable right now. Please try again in a moment."


def seconds_since(start: float) -> float:
    return round(time.perf_counter() - start, 3)


# The booking database (docker compose up -d). Connections are only opened when a message needs one.
booking_database = session_factory


def availability_facts_for(text: str, conversation_id: str, owner: int | None = None) -> list[str]:
    """Real free times for the doctor and day asked about (read-only).

    If the booking database is down, the chat still works, just without availability facts.
    """
    earlier = [m["content"] for m in get_history(conversation_id, owner) if m["role"] == "user"]
    try:
        with booking_database() as session:
            return look_up_availability(session, text, earlier)
    except SQLAlchemyError:
        logger.warning(json.dumps({"event": "availability_unavailable", "conversation_id": conversation_id}))
        return []


def answer(conversation_id: str, text: str, *, owner: int | None = None,
           patient_facts: list[str] | None = None, user=None, db=None) -> dict:
    # pylint: disable=too-many-locals  # each step's result is kept for the diagnostics returned below
    """Answer the user's message from the hospital documents and lookups, and remember the turn.

    owner: the signed-in user's ID (None if not signed in): whose conversation this is.
    patient_facts: the signed-in patient's own record as sentences (app/patient_context.py), or None.
    user: the signed-in User (or None). In agent mode, a patient's tools act for them: from the login, never the chat.
    db: the request's database session, where a prepared change is saved.
    """
    start = time.perf_counter()

    # 1. Find the document excerpts relevant to this message.
    try:
        sources = search(text)
    except KnowledgeError as error:
        logger.warning(json.dumps({"event": "knowledge_search_failed", "conversation_id": conversation_id,
                                    "reason": str(error)}))
        raise ServiceUnavailable(UNAVAILABLE_MESSAGE) from error
    search_seconds = seconds_since(start)

    # 2. Check doctor and department names against the hospital's complete lists, and look up real free
    #    times if the message asks about them (all exact and deterministic; read-only).
    lookup_start = time.perf_counter()
    doctor_facts = look_up_doctors(text)
    department_facts = look_up_departments(text)
    availability_facts = availability_facts_for(text, conversation_id, owner)
    lookup_seconds = seconds_since(lookup_start)

    # 3. Send the conversation so far, plus this message with its excerpts and lookups attached, to the model.
    question_with_documents = {
        "role": "user",
        "content": add_documents_to_question(
            text, sources, doctor_facts=doctor_facts, department_facts=department_facts,
            availability_facts=availability_facts, patient_facts=patient_facts),
    }
    #    As an agent (settings.assistant_mode), the model may also use tools, and prepare changes for a patient.
    try:
        conversation = get_history(conversation_id, owner) + [question_with_documents]
        if settings.assistant_mode == "agent":
            result = run_agent(conversation, ToolContext(user=user, conversation_id=conversation_id, session=db,
                                                         facts=(patient_facts or []) + availability_facts), text)
        else:
            result = {**chat(conversation), "tool_calls": [], "prepared": []}
    except LLMError as error:
        logger.warning(json.dumps({"event": "llm_failed", "conversation_id": conversation_id,
                                    "reason": str(error)}))
        raise ServiceUnavailable(UNAVAILABLE_MESSAGE) from error

    # 4. A change the model PREPARED (agent mode): the card shows the code's summary, and the reply ends with it
    #    too, so a spoken reply always says exactly what "yes" will do, whatever the model wrote.
    prepared = result.pop("prepared")
    result["pending_action"] = prepared[-1].public() if prepared else None
    if prepared:
        result["reply"] = (f"{result['reply'].strip()}\n\nTo confirm: {prepared[-1].summary} "
                           "Press Confirm, or say yes.").strip()

    # 5. Remember the plain message (without the excerpts), and only after it succeeded.
    save_turn(
        conversation_id,
        {"role": "user", "content": text},
        {"role": "assistant", "content": result["reply"]},
        owner,
    )

    result["sources"] = [{"title": source.title, "section": source.section} for source in sources]
    # Diagnostics: exactly which evidence the answer was based on, and where the time went.
    result["retrieval"] = [
        {"chunk_id": source.chunk_id, "doc_id": source.doc_id, "distance": source.distance} for source in sources
    ]
    result["lookups"] = {"doctors": len(doctor_facts), "departments": len(department_facts),
                         "availability": len(availability_facts), "patient": len(patient_facts or [])}
    # The verified facts the model was given, for debugging ("why did it say 14:15?") and for the answer
    # evaluation's fact checker. They contain hospital data and free times only, never patient data.
    result["facts"] = doctor_facts + department_facts + availability_facts
    result.pop("message", None)  # the model's raw turn; its text is result["reply"]
    result["timings"] = {
        "search_seconds": search_seconds,
        "lookup_seconds": lookup_seconds,
        "llm_seconds": result["seconds"],
        "total_seconds": seconds_since(start),
    }
    logger.info(json.dumps({
        "event": "answer",
        "conversation_id": conversation_id,
        "model": result["model"],
        "prompt_version": result["prompt_version"],
        "chunk_ids": [source.chunk_id for source in sources],
        "lookups": result["lookups"],
        "tools": [call["tool"] for call in result["tool_calls"]],
        "input_tokens": result["input_tokens"],
        "output_tokens": result["output_tokens"],
        **result["timings"],
    }))
    return result
