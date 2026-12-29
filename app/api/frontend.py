"""Serving the React app (frontend/, built into frontend/dist by `npm run build`).

The React app is a "single-page application": one index.html plus JavaScript that draws every page in the browser.
So any address that isn't an API call or a real file (e.g. /staff/patients/P-1001, opened from a bookmark) gets
index.html, and React's router shows the right page. Unknown /api/... addresses still get a JSON 404.

During development you don't need this: `npm run dev` serves the app on port 5173 with instant reloads, and sends
/api calls here. This is for running everything from one server (as in Docker).
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse

from app.errors import AppError

router = APIRouter(include_in_schema=False)

DIST = Path(__file__).parent.parent.parent / "frontend" / "dist"

NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>CareVoice AI</title>
<body style="font-family: system-ui; max-width: 40rem; margin: 4rem auto; line-height: 1.5">
<h1>CareVoice AI</h1>
<p>The API is running, but the web app hasn't been built yet. Either build it once:</p>
<pre>cd frontend
npm install
npm run build</pre>
<p>or, while developing, run <code>npm run dev</code> in <code>frontend/</code> and open
<a href="http://localhost:5173">http://localhost:5173</a>.</p>
<p>The API documentation is at <a href="/docs">/docs</a>.</p>"""


class ApiNotFound(AppError):
    status_code = 404
    code = "not_found"


@router.get("/{path:path}")
def single_page_app(path: str):
    if path == "api" or path.startswith("api/"):
        raise ApiNotFound(f"There is no API endpoint /{path}.")
    index = DIST / "index.html"
    if not index.exists():
        return HTMLResponse(NOT_BUILT)
    file = (DIST / path).resolve()
    # A real file inside dist/ (JavaScript, CSS, the icon) is sent as it is. resolve() + the parent check stop
    # "../" tricks from reading files outside dist/.
    if path and file.is_file() and DIST.resolve() in file.parents:
        # Vite gives built files a content hash in their name (index-B4yKSpWE.js), so they can be cached forever.
        cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
        return FileResponse(file, headers={"Cache-Control": cache})
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
