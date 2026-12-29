"""The CareVoice AI web server: this file only ASSEMBLES the application from its parts.

Run:
    uv run fastapi dev app/main.py --port 8010

    http://127.0.0.1:8010/          the chat page
    http://127.0.0.1:8010/docs      interactive API documentation (every endpoint, try them out)
    http://127.0.0.1:8010/api/...   the API (app/api/)
    http://127.0.0.1:8010/mcp/      the MCP tools for AI agents (app/mcp_server.py)

Where things live:
    app/config.py      settings          app/errors.py       one error format for every endpoint
    app/middleware.py  request IDs, logs app/api/*.py        the endpoints, grouped by area
    app/assistant.py   answering         app/appointments.py booking rules
    app/auth.py        accounts, logins  app/api/deps.py     who is logged in, and which roles may do what
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import admin, assistant, auth, clinic, frontend, patient, staff, system
from app.config import settings
from app.errors import install_error_handlers
from app.mcp_server import server as mcp_server
from app.middleware import install_request_logging

# Show our diagnostic log lines (e.g. "carevoice.retrieval") in the server's terminal.
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
logging.basicConfig(level=settings.log_level, format=LOG_FORMAT)
logging.getLogger("httpx").setLevel(logging.WARNING)  # hide httpx's line for every request it sends
logging.getLogger("carevoice").setLevel(settings.log_level)
if settings.log_file:
    # One unwrapped line per event, whatever the terminal does with them (fastapi dev wraps long lines).
    Path(settings.log_file).parent.mkdir(parents=True, exist_ok=True)
    log_file = RotatingFileHandler(settings.log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    log_file.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger("carevoice").addHandler(log_file)

# The MCP tools, as their own small web app. Stateless: every request stands alone and carries its own session
# token, so there's no MCP connection state to keep between requests.
mcp_app = mcp_server.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Start the MCP tools' request handling with the server, and stop it on shutdown."""
    async with mcp_app.router.lifespan_context(mcp_app):
        yield


app = FastAPI(title="CareVoice AI", version="0.2.0", lifespan=lifespan)

# Middleware runs around every request. The one added LAST runs FIRST (outermost), so CORS headers are added
# even to error responses.
install_request_logging(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,  # only our own frontend, never "*"
    allow_credentials=True,  # lets the browser send the login (refresh) cookie
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)
install_error_handlers(app)

app.include_router(system.router)
app.include_router(auth.router)
app.include_router(clinic.router)
app.include_router(patient.router)
app.include_router(staff.router)
app.include_router(assistant.router)
app.include_router(admin.router)
app.mount("/mcp", mcp_app)
app.include_router(frontend.router)  # LAST: it answers every other address with the React app
