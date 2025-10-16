#!/bin/sh
set -e

# Optional: run migrations + collectstatic unless explicitly disabled
# if [ "${DISABLE_MIGRATE:-0}" != "1" ]; then
#   echo "Applying migrations..."
#   uv run python manage.py migrate --noinput
# fi
uv run python manage.py migrate --noinput

# if [ "${DISABLE_COLLECTSTATIC:-0}" != "1" ]; then
#   echo "Collecting static files..."
#   uv run python manage.py collectstatic --noinput
# fi
uv run python manage.py collectstatic --noinput
exec uv run python manage.py runserver 0.0.0.0:8000
