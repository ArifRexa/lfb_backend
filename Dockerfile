# Stable Python base
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_SYSTEM_PYTHON=1 \
    UV_LINK_MODE=copy \
    PYTHONPATH=/app \
    PATH="/root/.local/bin:${PATH}"

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
# System deps (libmagic if you use python-magic, libpq for psycopg, curl for healthcheck)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    libmagic1 \
    && rm -rf /var/lib/apt/lists/*


# Copy dependency manifests first for better caching
COPY pyproject.toml uv.lock* /app/

ENV UV_PROJECT_ENVIRONMENT=/usr/local/.venv
RUN if [ -f uv.lock ]; then uv sync --frozen --no-dev; else uv sync --no-dev; fi

# Copy the rest of the app
COPY . .

# Optional: collect static in CI/prod


EXPOSE 8000
EXPOSE 7700
EXPOSE 5432

# Entrypoint does migrate + runserver by default (dev). Switch to gunicorn for prod.
COPY entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

# ENTRYPOINT ["/entrypoint.sh"]
