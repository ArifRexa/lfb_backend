#!/bin/sh
set -e

# Ensure deps are synced inside the container (dev-friendly)
if [ -f uv.lock ]; then
  uv sync --frozen --no-dev
else
  uv sync --no-dev
fi

# Wait for DB if needed (simple loop; swap for a wait-for-it script if you prefer)
echo "Waiting for Postgres at $DEF_DB_HOST..."
for i in $(seq 1 60); do
  if uv run python - <<'PY'
import os, psycopg2
try:
    psycopg2.connect(
        dbname=os.environ.get("DEF_DB_NAME"),
        user=os.environ.get("DEF_DB_USER"),
        password=os.environ.get("DEF_DB_PASSWORD"),
        host=os.environ.get("DEF_DB_HOST","db"),
        port=5432,
        connect_timeout=2
    ).close()
    print("DB OK")
except Exception as e:
    raise SystemExit(1)
PY
  then break; fi
  sleep 2
done

# Run migrations
uv run python manage.py migrate --noinput

# Development server (hot reload). For production, comment this and uncomment gunicorn.
exec uv run python manage.py runserver 0.0.0.0:8000
# exec uv run gunicorn app.wsgi:application --bind 0.0.0.0:8000 --timeout 180
