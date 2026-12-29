"""The assistant's endpoints: typed chat, voice chat, and speech-to-text on its own.

The work itself happens in app/assistant.py (answering) and app/speech.py (speech-to-text). This file only
deals with HTTP: checking the uploaded file, reading the form, and shaping the response.

Anyone may use the assistant. When the request carries a patient's login (Authorization: Bearer ...), the
assistant also gets a summary of that patient's own record (app/patient_context.py), and the conversation
belongs to that account.

Confirming a change the assistant prepared (app/chat_actions.py) is decided HERE, by the server, never by the
model: a plain "yes" or "no" to a pending action is answered without the model, and the chat's Confirm and
"Not now" buttons call /api/chat/actions/{action_id}/confirm and /decline.
"""

import time

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from app import chat_actions
from app.api.deps import Database, OptionalUser, PatientUser
from app.assistant import answer
from app.audit import RequestInfo, request_info
from app.availability_lookup import current_time
from app.conversations import new_conversation_id, save_turn
from app.models import User
from app.patient_context import patient_facts
from app.speech import AudioError, transcribe

router = APIRouter(prefix="/api", tags=["assistant"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


def transcribe_upload(file: UploadFile) -> dict:
    """Check an uploaded audio file, then turn it into text."""
    # Check the input before doing any expensive work.
    if not (file.content_type or "").startswith("audio/"):
        raise HTTPException(
            status_code=415,
            detail="Please upload an audio file (for example WAV, MP3, M4A or WebM).",
        )
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The file is too large. The limit is 10 MB.")

    try:
        return transcribe(file.file)
    except AudioError as error:
        raise HTTPException(
            status_code=422,
            detail="The audio could not be read. The file may be damaged or empty.",
        ) from error


@router.post("/transcribe")
def transcribe_audio(file: UploadFile):
    """Speech to text only."""
    result = transcribe_upload(file)
    result["filename"] = file.filename
    return result


class ChatRequest(BaseModel):
    """What the browser sends to /api/chat."""

    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None  # leave empty to start a new conversation


def answer_for(user: User | None, db, conversation_id: str, text: str, info: RequestInfo | None = None) -> dict:
    """Answer as the assistant, knowing who's asking (if anyone)."""
    now = current_time()
    if user is not None and user.role == "patient":
        action = chat_actions.pending(user.id, conversation_id, now)
        # A plain yes or no to the change waiting for confirmation: decided by the server, not the model.
        if action is not None and chat_actions.is_yes(text, action.kind):
            return server_reply(user, db, conversation_id, text,
                                chat_actions.confirm(db, user, conversation_id, action_id=None, now=now, info=info))
        if action is not None and chat_actions.is_no(text):
            return server_reply(user, db, conversation_id, text, chat_actions.decline(user, conversation_id, now))
    return answer(conversation_id, text, owner=user.id if user else None,
                  patient_facts=patient_facts(db, user, now), user=user, db=db)


def server_reply(user: User, db, conversation_id: str, said: str, outcome: chat_actions.Outcome) -> dict:
    """The reply to a confirmation, written by the code. Saved in the conversation, so the model knows later."""
    db.commit()  # the change and its audit log line (nothing to commit if nothing changed)
    save_turn(conversation_id, {"role": "user", "content": said},
              {"role": "assistant", "content": outcome.reply}, user.id)
    return {"reply": outcome.reply, "conversation_id": conversation_id, "sources": [], "retrieval": [],
            "lookups": {}, "facts": [], "tool_calls": [], "model": "none (handled by the server)",
            "prompt_version": "-", "seconds": 0.0, "action_done": outcome.done,
            "pending_action": outcome.still_pending.public() if outcome.still_pending else None}


class ActionRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=100)


@router.post("/chat/actions/{action_id}/confirm")
def confirm_action(action_id: str, body: ActionRequest, user: PatientUser, request: Request, db: Database):
    """The chat's Confirm button: make the change the assistant prepared (only the one shown on that card)."""
    outcome = chat_actions.confirm(db, user, body.conversation_id, action_id=action_id, now=current_time(),
                                   info=request_info(request))
    return server_reply(user, db, body.conversation_id, "(Pressed Confirm)", outcome)


@router.post("/chat/actions/{action_id}/decline")
def decline_action(action_id: str, body: ActionRequest, user: PatientUser, db: Database):
    """The chat's "Not now" button: forget the prepared change."""
    action = chat_actions.pending(user.id, body.conversation_id, current_time())
    if action is None or action.action_id != action_id:
        return server_reply(user, db, body.conversation_id, "(Pressed Not now)",
                            chat_actions.Outcome("OK. Nothing was changed.", False))
    return server_reply(user, db, body.conversation_id, "(Pressed Not now)",
                        chat_actions.decline(user, body.conversation_id, current_time()))


@router.post("/chat")
def chat_with_assistant(body: ChatRequest, user: OptionalUser, db: Database, request: Request):
    """A typed message in, the assistant's reply out."""
    conversation_id = body.conversation_id or new_conversation_id()
    result = answer_for(user, db, conversation_id, body.message, request_info(request))
    result["conversation_id"] = conversation_id
    return result


@router.post("/voice-chat")
def voice_chat(user: OptionalUser, db: Database, file: UploadFile, request: Request,
               conversation_id: str | None = Form(default=None)):
    """A recording in, the assistant's reply out: speech-to-text and the LLM in one request."""
    start_time = time.perf_counter()
    conversation_id = conversation_id or new_conversation_id()

    speech = transcribe_upload(file)
    if not speech["text"]:
        raise HTTPException(status_code=422, detail="No speech was detected. Please try again.")

    result = answer_for(user, db, conversation_id, speech["text"], request_info(request))

    return {
        "transcript": speech["text"],
        "reply": result["reply"],
        "sources": result["sources"],
        "retrieval": result["retrieval"],
        "lookups": result["lookups"],
        "facts": result["facts"],
        "pending_action": result.get("pending_action"),
        "action_done": result.get("action_done"),
        "conversation_id": conversation_id,
        "model": result["model"],
        "prompt_version": result["prompt_version"],
        "audio_seconds": speech["audio_seconds"],
        "transcribe_seconds": speech["processing_seconds"],
        "llm_seconds": result["seconds"],
        "total_seconds": round(time.perf_counter() - start_time, 2),
    }
