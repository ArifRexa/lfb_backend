#!/bin/sh
set -e

echo "Waiting for PostgreSQL..."
while ! nc -z ${DEF_DB_HOST:-db} ${DEF_DB_PORT:-5432}; do
  sleep 1
done
echo "PostgreSQL started"

echo "Waiting for Redis..."
while ! nc -z ${CHANNEL_REDIS_HOST:-redis} 6379; do
  sleep 1
done
echo "Redis started"

echo "Starting Celery..."
exec "$@"
