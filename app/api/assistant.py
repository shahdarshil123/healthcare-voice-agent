"""The assistant's endpoints: typed chat, voice chat, and speech-to-text on its own.

The work itself happens in app/assistant.py (answering) and app/speech.py (speech-to-text). This file only
deals with HTTP: checking the uploaded file, reading the form, and shaping the response.

Anyone may use the assistant. When the request carries a patient's login (Authorization: Bearer ...), the
assistant also gets a summary of that patient's own record (app/patient_context.py), and the conversation
belongs to that account.
"""

import time

from fastapi import APIRouter, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.api.deps import Database, OptionalUser
from app.assistant import answer
from app.availability_lookup import current_time
from app.conversations import new_conversation_id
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


def answer_for(user: User | None, db, conversation_id: str, text: str) -> dict:
    """Answer as the assistant, knowing who's asking (if anyone)."""
    return answer(conversation_id, text, owner=user.id if user else None,
                  patient_facts=patient_facts(db, user, current_time()))


@router.post("/chat")
def chat_with_assistant(request: ChatRequest, user: OptionalUser, db: Database):
    """A typed message in, the assistant's reply out."""
    conversation_id = request.conversation_id or new_conversation_id()
    result = answer_for(user, db, conversation_id, request.message)
    result["conversation_id"] = conversation_id
    return result


@router.post("/voice-chat")
def voice_chat(user: OptionalUser, db: Database, file: UploadFile,
               conversation_id: str | None = Form(default=None)):
    """A recording in, the assistant's reply out: speech-to-text and the LLM in one request."""
    start_time = time.perf_counter()
    conversation_id = conversation_id or new_conversation_id()

    speech = transcribe_upload(file)
    if not speech["text"]:
        raise HTTPException(status_code=422, detail="No speech was detected. Please try again.")

    result = answer_for(user, db, conversation_id, speech["text"])

    return {
        "transcript": speech["text"],
        "reply": result["reply"],
        "sources": result["sources"],
        "retrieval": result["retrieval"],
        "lookups": result["lookups"],
        "facts": result["facts"],
        "conversation_id": conversation_id,
        "model": result["model"],
        "prompt_version": result["prompt_version"],
        "audio_seconds": speech["audio_seconds"],
        "transcribe_seconds": speech["processing_seconds"],
        "llm_seconds": result["seconds"],
        "total_seconds": round(time.perf_counter() - start_time, 2),
    }
