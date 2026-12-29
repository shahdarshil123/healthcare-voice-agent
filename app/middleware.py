"""Request IDs and one log line per request.

Every request gets an ID (or keeps the one the caller sent in "X-Request-ID"). The ID is:
- returned in the response's "X-Request-ID" header and inside every error body (app/errors.py);
- written in the log line for the request.
So when a user reports "it said something went wrong", the ID leads straight to the right log lines.

Middleware is code that runs around EVERY request: before the endpoint, and after it has answered.
"""

import json
import logging
import re
import time
import uuid

from fastapi import FastAPI, Request

logger = logging.getLogger("carevoice.requests")

# Only accept a caller's ID if it looks like an ID, so nobody can inject odd text into our logs.
VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def install_request_logging(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id_and_log(request: Request, call_next):
        sent_id = request.headers.get("X-Request-ID", "")
        request_id = sent_id if VALID_REQUEST_ID.match(sent_id) else uuid.uuid4().hex
        request.state.request_id = request_id

        start = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id

        # The path only, never the query string or body: they could contain personal information.
        logger.info(json.dumps({
            "event": "request",
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "seconds": round(time.perf_counter() - start, 3),
        }))
        return response
