# syntax=docker/dockerfile:1.7

############################
# Stage 0: base toolchain
############################
FROM python:3.13-slim AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# Install OS runtime deps only (no compilers here)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 libmagic1 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install uv (single static binary)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/
WORKDIR /app

############################
# Stage 1: builder (wheels)
############################
FROM base AS builder
# Builder needs headers/compilers to build wheels
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential gcc pkg-config libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Keep venv isolated so we can copy just it
ENV VENV=/opt/venv
RUN python -m venv "$VENV"
ENV PATH="$VENV/bin:$PATH"

# Copy only dependency manifests to leverage layer cache
# Support either pyproject+uv.lock OR requirements*.txt
COPY pyproject.toml uv.lock* requirements*.txt* ./ 

# Install deps with uv (prefer lock if present)
# Use BuildKit cache to speed up rebuilds
RUN --mount=type=cache,target=/root/.cache \
    set -eux; \
    if [ -f uv.lock ]; then \
    uv export --locked --no-dev -o /tmp/requirements.lock.txt; \
    uv pip install --system --no-cache-dir -r /tmp/requirements.lock.txt; \
    elif ls requirements*.txt >/dev/null 2>&1; then \
    uv pip install --system --no-cache-dir -r requirements.txt; \
    else \
    echo "No lock/requirements found; skipping deps"; \
    fi
############################
# Stage 2: runtime (tiny)
############################
FROM base AS runtime
# Create a non-root user
# RUN useradd -m -u 10001 appuser
ENV VENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app

# Copy Python env only (no compilers)
COPY --from=builder /opt/venv /opt/venv

# Copy application code
WORKDIR /app
COPY . .
EXPOSE 8000
# Entrypoint
COPY entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh
# \
# && chown -R appuser:appuser /app /entrypoint.sh /opt/venv
# USER appuser

# ENTRYPOINT ["/entrypoint.sh"]
