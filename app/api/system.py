"""System endpoints: the web page, and the two checks that deployment tools use.

- /health ("liveness"): is the server process running? Cheap, checks nothing else.
- /ready ("readiness"): can it do its job? Checks PostgreSQL, Ollama and the knowledge base. A load balancer
  sends traffic only to a server that is ready, and an operator sees at a glance which part is down.
"""

import time
from pathlib import Path

import httpx
from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text

from app import database, knowledge
from app.config import settings

router = APIRouter(tags=["system"])

# The current web page. Part E replaces it with the React app.
FRONTEND_PAGE = Path(__file__).parent.parent.parent / "frontend" / "index.html"


@router.get("/", include_in_schema=False)
def home():
    return FileResponse(FRONTEND_PAGE)


@router.get("/health")
def health():
    return {"status": "ok"}


def check_database() -> None:
    with database.session_factory() as session:
        session.execute(text("SELECT 1"))


def check_ollama() -> None:
    httpx.get(f"{settings.ollama_url}/api/tags", timeout=2).raise_for_status()


def check_knowledge_base() -> None:
    if knowledge.get_collection().count() == 0:
        raise RuntimeError("the knowledge base is empty: run ingest.py")


CHECKS = {"database": check_database, "ollama": check_ollama, "knowledge_base": check_knowledge_base}


@router.get("/ready")
def ready():
    """Run every check; 200 if all pass, 503 (with the failing parts) if any fails."""
    results = {}
    for name, check in CHECKS.items():
        start = time.perf_counter()
        try:
            check()
            results[name] = {"ok": True}
        except Exception as error:  # pylint: disable=broad-exception-caught  # any failure means "not ready"
            # The error's type only: its message could contain connection details such as a password.
            results[name] = {"ok": False, "error": type(error).__name__}
        results[name]["seconds"] = round(time.perf_counter() - start, 3)

    all_ok = all(result["ok"] for result in results.values())
    return JSONResponse({"status": "ready" if all_ok else "not_ready", "checks": results},
                        status_code=200 if all_ok else 503)
