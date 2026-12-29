#!/bin/sh
# What the container runs when it starts: bring the database up to date, then start the server.
set -e

echo "Applying database migrations..."
alembic upgrade head

echo "Starting CareVoice AI on port 8000..."
# --proxy-headers: trust X-Forwarded-For from a reverse proxy in front, so the audit log records real client IPs.
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips="*"
