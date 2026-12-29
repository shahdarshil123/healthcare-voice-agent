"""Shared test setup. Pytest loads this file automatically and makes its fixtures available to every test."""

# Pytest passes fixtures in by parameter name, which Pylint misreads as unused or shadowed names.
# pylint: disable=redefined-outer-name,unused-argument
# The app is imported after one setting is changed (below), on purpose.
# pylint: disable=wrong-import-position

import os
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from alembic.config import Config

# Tests don't write to the developer's log file (read when app.config is first imported, just below).
os.environ["CAREVOICE_LOG_FILE"] = ""

from app import assistant, conversations
from app.api import assistant as assistant_api
from app.config import settings
from app.database import database_url, get_db, make_engine, make_session_factory
from app.main import app
from app.rate_limit import ALL_LIMITERS

ROOT = Path(__file__).parent.parent
TEST_DATABASE = "carevoice_test"


@pytest.fixture(autouse=True)
def pipeline_mode_by_default(monkeypatch):
    """Every test starts in pipeline mode, whatever the developer's .env says; agent tests switch it themselves."""
    monkeypatch.setattr(settings, "assistant_mode", "pipeline")


@pytest.fixture(autouse=True)
def empty_memory(monkeypatch):
    """Give every test an empty conversation memory, so tests can't affect each other."""
    monkeypatch.setattr(conversations, "_conversations", {})


@pytest.fixture
def no_documents(monkeypatch):
    """Replace the real knowledge base search (which needs Ollama) with one that finds nothing."""
    monkeypatch.setattr(assistant, "search", lambda question: [])


@pytest.fixture
def no_availability(monkeypatch):
    """Replace the availability lookup (which reads the booking database) with one that finds nothing."""
    monkeypatch.setattr(assistant, "availability_facts_for", lambda text, conversation_id, owner=None: [])


@dataclass
class FakeLLM:
    """Stands in for app.llm.chat: replies instantly and predictably, and records what it was sent."""

    reply: str = "This is a fake reply."
    received: list = field(default_factory=list)

    def __call__(self, messages):
        self.received.append(messages)
        return {
            "reply": self.reply,
            "model": "fake-model",
            "prompt_version": "test",
            "input_tokens": 0,
            "output_tokens": 0,
            "seconds": 0.0,
        }


@pytest.fixture
def fake_llm(monkeypatch):
    """Replace the real model with a fake one. Use .received to see what was sent, .reply for its answer."""
    fake = FakeLLM()
    # Replace "chat" inside app.assistant, because that's where answer() looks it up.
    monkeypatch.setattr(assistant, "chat", fake)
    return fake


@pytest.fixture(scope="session")
def db_engine():
    """A fresh test database for this test run: created, migrated with Alembic, and seeded. Never the dev database."""
    admin = make_engine().execution_options(isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE IF EXISTS {TEST_DATABASE} WITH (FORCE)"))
            connection.execute(text(f"CREATE DATABASE {TEST_DATABASE}"))
    except OperationalError:
        message = "PostgreSQL isn't running. Start it with: docker compose up -d"
        if os.environ.get("CI"):  # on GitHub Actions a missing database is an error, not a reason to skip
            pytest.fail(message)
        pytest.skip(message)
    finally:
        admin.dispose()

    url = make_url(database_url()).set(database=TEST_DATABASE).render_as_string(hide_password=False)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["configure_logging"] = False
    command.upgrade(config, "head")  # the real migrations, so they're tested too

    engine = make_engine(url)
    from seed import seed_database  # pylint: disable=import-outside-toplevel
    with make_session_factory(engine)() as session, session.begin():
        seed_database(session)
    yield engine
    engine.dispose()


@pytest.fixture
def db(db_engine):
    """A session whose changes are all undone after the test, so every test starts from the seed data."""
    connection = db_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def fresh_rate_limits():
    """Every test starts with no recent login attempts, so tests can't trip each other's rate limits."""
    for limiter in ALL_LIMITERS:
        limiter.reset()


@pytest.fixture
def api_db(db_engine):
    """Point the API's database (get_db) at the test database, inside a transaction undone after the test.

    Endpoints commit as usual; here a commit only ends a savepoint, so the final rollback undoes everything.
    Yields a session factory, for the test to look at (or prepare) the data itself.
    """
    connection = db_engine.connect()
    transaction = connection.begin()
    factory = sessionmaker(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)

    def test_database():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = test_database
    yield factory
    app.dependency_overrides.pop(get_db, None)
    transaction.rollback()
    connection.close()


TEST_PASSWORD = "a long enough password"


@pytest.fixture
def login_as(api_db):
    """A function that creates an account and logs in through the API, returning the Authorization header.

        login_as(client, "P-1001")          a patient account for fictional patient P-1001
        login_as(client, role="staff")      a staff (or admin) account
    """
    from app.auth import create_user  # pylint: disable=import-outside-toplevel
    from app.models import Patient  # pylint: disable=import-outside-toplevel

    def log_in(client, patient_id: str | None = None, role: str = "patient", email: str | None = None) -> dict:
        email = email or f"{(patient_id or role).lower()}@example.com"
        with api_db() as session:
            name = "Test User"
            if patient_id:
                patient = session.get(Patient, patient_id)
                name = f"{patient.first_name} {patient.last_name}"
            create_user(session, email=email, password=TEST_PASSWORD, full_name=name, role=role,
                        patient_id=patient_id)
            session.commit()
        response = client.post("/api/auth/login", json={"email": email, "password": TEST_PASSWORD})
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return log_in


@pytest.fixture
def fake_speech(monkeypatch):
    """Replace Whisper with a fake that always 'hears' the same sentence."""

    def fake_transcribe(audio):
        return {"text": "What are the visiting hours?", "audio_seconds": 2.0, "processing_seconds": 0.1}

    monkeypatch.setattr(assistant_api, "transcribe", fake_transcribe)
