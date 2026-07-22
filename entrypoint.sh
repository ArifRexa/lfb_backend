#!/bin/sh
set -e

DB_HOST="${DEF_DB_HOST:-db}"
DB_PORT="${DEF_DB_PORT:-5432}"
REDIS_HOST="${CHANNEL_REDIS_HOST:-redis}"
REDIS_PORT="${CHANNEL_REDIS_PORT:-6379}"

echo "Waiting for PostgreSQL at ${DB_HOST}:${DB_PORT}..."
python - <<'PY'
import os
import socket
import time

host = os.getenv("DEF_DB_HOST", "db")
port = int(os.getenv("DEF_DB_PORT", "5432"))
while True:
    try:
        with socket.create_connection((host, port), timeout=2):
            break
    except OSError:
        time.sleep(1)
PY
echo "PostgreSQL started"

echo "Waiting for Redis at ${REDIS_HOST}:${REDIS_PORT}..."
python - <<'PY'
import os
import socket
import time

host = os.getenv("CHANNEL_REDIS_HOST", "redis")
port = int(os.getenv("CHANNEL_REDIS_PORT", "6379"))
while True:
    try:
        with socket.create_connection((host, port), timeout=2):
            break
    except OSError:
        time.sleep(1)
PY
echo "Redis started"

# echo "Running migrations..."
# python manage.py migrate --noinput

if [ "${RUN_COLLECTSTATIC:-0}" = "1" ]; then
  echo "Collecting static files..."
  python manage.py collectstatic --noinput

  # Files: 644 (rw-r--r--), Directories: 755 (rwxr-xr-x)
  echo "Setting static file permissions..."
  find /app/staticfiles -type d -exec chmod 755 {} \; 2>/dev/null || true
  find /app/staticfiles -type f -exec chmod 644 {} \; 2>/dev/null || true
fi

exec "$@"
