#!/bin/bash
set -e


echo "Running migrations..."
python manage.py migrate --noinput

echo "Collecting static files..."
python manage.py collectstatic --noinput

# Files: 644 (rw-r--r--), Directories: 755 (rwxr-xr-x)
echo "Setting static file permissions..."
find /app/staticfiles -type d -exec chmod 755 {} \; 2>/dev/null || true
find /app/staticfiles -type f -exec chmod 644 {} \; 2>/dev/null || true

echo "Starting server..."
exec python manage.py runserver 0.0.0.0:8000
exec "$@"