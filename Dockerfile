# Stage 1: build deps (wheels) once, reuse across runs
FROM python:3.13-slim AS deps

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# System deps: Django/Postgres/Pillow + pycairo (xhtml2pdf → svglib → rlpycairo)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl build-essential libpq-dev gcc \
    pkg-config libcairo2-dev \
    && rm -rf /var/lib/apt/lists/*

# Install uv
RUN curl -LsSf https://astral.sh/uv/install.sh | sh
ENV PATH="/root/.local/bin:${PATH}"

WORKDIR /app

# Copy only dependency manifests first for better layer caching
# If you use pyproject, keep this; if you use requirements.txt, see below.
COPY pyproject.toml uv.lock* ./

# Optional: if you still have requirements.txt, uncomment:
# COPY requirements.txt ./

# Install project dependencies into the SYSTEM Python (no venv)
# If using pyproject (PEP 621):
RUN uv pip install --system --no-cache .

# If using requirements.txt instead, replace the line above with:
# RUN uv pip install --system --no-cache -r requirements.txt

# Stage 2: runtime image
FROM python:3.13-slim AS app

ARG APP_UID=1000
ARG APP_GID=1000

# Security: create a non-root user aligned with host bind-mount permissions
RUN groupadd -g ${APP_GID} appuser \
    && useradd -m -u ${APP_UID} -g appuser appuser

# Copy over system libs used at runtime (optional: keep runtime tiny)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl git \
    libpq5 libmagic-dev libcairo2 \
    && rm -rf /var/lib/apt/lists/*

# Match env defaults
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Copy installed packages from deps layer (system site-packages)
# (Python slim image keeps site-packages in /usr/local/lib/python3.13/site-packages)
COPY --from=deps /usr/local/lib/python3.13 /usr/local/lib/python3.13
COPY --from=deps /usr/local/bin /usr/local/bin

# App code last (best caching)
COPY . .

# Entrypoints
COPY entrypoint.sh /entrypoint.sh
COPY entrypoint-celery.sh /entrypoint-celery.sh
RUN chmod +x /entrypoint.sh /entrypoint-celery.sh

# Static/media dirs (if not already in repo)
RUN mkdir -p /app/staticfiles /app/mediafiles \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000
# Default CMD can be overridden by compose; keep a safe default
# CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
# ENTRYPOINT [ "/entrypoint.sh" ]
