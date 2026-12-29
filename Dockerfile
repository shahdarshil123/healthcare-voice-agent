# CareVoice AI as one container: the FastAPI server, which also serves the built React app.
#
# Two stages ("multi-stage build"): the first uses Node to build the React app into plain files; the second is
# the Python image that runs the server. Node and the frontend's node_modules never reach the final image.
#
#   docker compose --profile app up -d --build     (see docker-compose.yml)

# ---------- Stage 1: build the React app ----------
FROM node:22-alpine AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- Stage 2: the Python server ----------
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.10.2 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"
WORKDIR /app

# Dependencies first, in their own layer: rebuilt only when pyproject.toml or uv.lock change, not on every code edit.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini seed.py create_admin.py ingest.py ./
COPY alembic/ alembic/
COPY app/ app/
COPY data/documents/ data/documents/
COPY data/synthetic/ data/synthetic/
COPY --from=frontend /frontend/dist frontend/dist
COPY docker/start.sh /usr/local/bin/start.sh

# Run as an ordinary user, not root: if the server were ever broken into, the attacker gets few rights.
RUN useradd --create-home carevoice \
    && mkdir -p data/chroma \
    && chown -R carevoice data \
    && chmod +x /usr/local/bin/start.sh
USER carevoice

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["start.sh"]
