"""Automatic checks for the CareVoice AI server.

Run:
    uv run pytest
"""

from pathlib import Path

from fastapi.testclient import TestClient

from app.api.assistant import MAX_UPLOAD_BYTES
from app.main import app

SAMPLE_AUDIO = Path(__file__).parent.parent / "data" / "samples" / "demo-question.wav"

# A pretend browser that sends requests straight to our app, without starting a real server.
client = TestClient(app)


def test_health_says_ok():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_the_web_app_is_served_for_any_page_address():
    for address in ("/", "/staff/patients/P-1001"):
        response = client.get(address)
        assert response.status_code == 200
        assert "CareVoice AI" in response.text


def test_an_unknown_api_address_is_still_a_json_404():
    response = client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_files_outside_the_built_app_cannot_be_read():
    response = client.get("/..%2F..%2Fpyproject.toml")

    assert "[project]" not in response.text


def test_transcribes_real_audio():
    with open(SAMPLE_AUDIO, "rb") as audio:
        response = client.post("/api/transcribe", files={"file": ("demo.wav", audio, "audio/wav")})

    assert response.status_code == 200
    result = response.json()
    assert "appointment" in result["text"].lower()
    assert result["audio_seconds"] > 0
    assert result["filename"] == "demo.wav"


def test_rejects_a_file_that_is_not_audio():
    response = client.post("/api/transcribe", files={"file": ("notes.txt", b"hello", "text/plain")})

    assert response.status_code == 415
    assert "audio file" in response.json()["error"]["message"]


def test_rejects_damaged_audio():
    fake_audio = b"this is not really audio" * 10
    response = client.post("/api/transcribe", files={"file": ("broken.wav", fake_audio, "audio/wav")})

    assert response.status_code == 422
    assert "could not be read" in response.json()["error"]["message"]


def test_rejects_a_file_that_is_too_large():
    too_big = b"\0" * (MAX_UPLOAD_BYTES + 1)
    response = client.post("/api/transcribe", files={"file": ("huge.wav", too_big, "audio/wav")})

    assert response.status_code == 413


def test_rejects_a_request_with_no_file():
    response = client.post("/api/transcribe")

    assert response.status_code == 422
