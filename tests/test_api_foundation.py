"""Tests for the backend foundation (Part A): settings, the error format, request IDs, CORS, and /ready.

None of these need Ollama, the knowledge base or PostgreSQL.
"""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import assistant as assistant_api
from app.api import system
from app.config import Settings
from app.main import app

client = TestClient(app)


# ---------- Settings ----------

def test_settings_reject_an_unknown_environment():
    with pytest.raises(ValidationError):
        Settings(environment="prodution")


def test_settings_can_be_set_with_environment_variables(monkeypatch):
    monkeypatch.setenv("CAREVOICE_OLLAMA_URL", "http://gpu-box:11434")
    assert Settings().ollama_url == "http://gpu-box:11434"


# ---------- One error format ----------

def test_an_unknown_path_uses_the_error_format():
    body = client.get("/api/does-not-exist").json()
    assert body["error"]["code"] == "not_found"
    assert body["error"]["request_id"]


def test_invalid_fields_are_listed():
    response = client.post("/api/chat", json={"message": ""})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["fields"][0]["field"] == "message"


def test_our_own_errors_keep_their_message():
    response = client.post("/api/transcribe", files={"file": ("notes.txt", b"hello", "text/plain")})

    assert response.json()["error"]["code"] == "unsupported_media_type"
    assert "audio file" in response.json()["error"]["message"]


def test_an_unexpected_crash_does_not_leak_details(monkeypatch):
    def crash(conversation_id, text):
        raise RuntimeError("password=secret in some internal message")

    monkeypatch.setattr(assistant_api, "answer", crash)
    response = TestClient(app, raise_server_exceptions=False).post("/api/chat", json={"message": "Hi"})

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "secret" not in response.text


# ---------- Request IDs ----------

def test_every_response_has_a_request_id():
    response = client.get("/health")
    assert len(response.headers["X-Request-ID"]) == 32


def test_a_request_id_sent_by_the_caller_is_kept():
    response = client.get("/health", headers={"X-Request-ID": "trace-123"})
    assert response.headers["X-Request-ID"] == "trace-123"


def test_a_strange_request_id_is_replaced():
    response = client.get("/health", headers={"X-Request-ID": "bad id\nwith a newline"})
    assert response.headers["X-Request-ID"] != "bad id\nwith a newline"


def test_the_error_body_and_header_share_the_request_id():
    response = client.get("/api/does-not-exist")
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


# ---------- CORS: which web pages may call the API ----------

def preflight(origin: str):
    return client.options("/api/chat", headers={"Origin": origin, "Access-Control-Request-Method": "POST"})


def test_the_react_dev_server_may_call_the_api():
    assert preflight("http://localhost:5173").headers["access-control-allow-origin"] == "http://localhost:5173"


def test_other_websites_may_not_call_the_api():
    assert "access-control-allow-origin" not in preflight("http://evil.example").headers


# ---------- /ready ----------

def ok():
    return None


def broken():
    raise ConnectionError("could not connect to user:password@host")


def test_ready_when_every_part_works(monkeypatch):
    monkeypatch.setattr(system, "CHECKS", {"database": ok, "ollama": ok})
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_not_ready_names_the_broken_part_without_its_details(monkeypatch):
    monkeypatch.setattr(system, "CHECKS", {"database": ok, "ollama": broken})
    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["ollama"] == {"ok": False, "error": "ConnectionError",
                                                   "seconds": response.json()["checks"]["ollama"]["seconds"]}
    assert "password" not in response.text


# ---------- Production safety ----------

def test_production_is_not_development():
    assert not Settings(environment="production", secret_key="x" * 40).is_development


def test_production_refuses_to_start_without_a_secret_key():
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(environment="production", secret_key="")
