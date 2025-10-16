# syntax=docker/dockerfile:1.7

FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 libmagic1 curl netcat-openbsd \
    build-essential gcc pkg-config libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

# Copy dependency files
COPY pyproject.toml uv.lock* ./

# Install dependencies directly to system (no venv, no dev dependencies)
RUN --mount=type=cache,target=/root/.cache \
    if [ -f uv.lock ]; then \
        uv export --frozen --no-dev -o /tmp/requirements.txt && \
        uv pip install --system --no-cache -r /tmp/requirements.txt; \
    else \
        uv pip install --system --no-cache -e .; \
    fi

# Copy application code
COPY . .

# Make entrypoint scripts executable
RUN chmod +x entrypoint.sh entrypoint-celery.sh

EXPOSE 8000

ENTRYPOINT ["/app/entrypoint.sh"]
