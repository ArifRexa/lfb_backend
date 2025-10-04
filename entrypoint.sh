#!/bin/sh
set -e

# Ensure deps are synced inside the container (dev-friendly)
if [ -f uv.lock ]; then
  uv sync --frozen --no-dev
else
  uv sync --no-dev
fi

uv run python manage.py migrate --noinput
uv run manage.py collectstatic --noinput
uv run python manage.py runserver 0.0.0.0:8000
