"""The connection to PostgreSQL (started with: docker compose up -d).

The address is the CAREVOICE_DATABASE_URL setting (see app/config.py), so tests and other machines can
point somewhere else.
"""

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings


def database_url() -> str:
    return settings.database_url


def make_engine(url: str | None = None) -> Engine:
    """An engine manages a pool of connections. pool_pre_ping checks a connection still works before using it.

    connect_timeout: give up after 5 seconds if PostgreSQL doesn't answer. Without it, a stopped database made
    requests hang for over 2 minutes before failing (seen on /ready with Docker Desktop stopped).
    """
    return create_engine(url or database_url(), pool_pre_ping=True, connect_args={"connect_timeout": 5})


def make_session_factory(engine: Engine) -> "sessionmaker[Session]":  # quoted: Pylint misreads the subscript
    """A Session is one unit of work: everything done in it is committed (or rolled back) together."""
    return sessionmaker(bind=engine, expire_on_commit=False)


# The server's one shared session factory. Creating it doesn't connect: connections are opened on first use.
session_factory = make_session_factory(make_engine())


def get_db() -> Iterator[Session]:
    """A FastAPI dependency: one database session per request, always closed afterwards.

    Use it in an endpoint as:  db: Session = Depends(get_db)
    """
    with session_factory() as session:
        yield session
