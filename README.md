# LFB Backend

## Installation

### Option A: Docker (Daphne production)
1. Copy `.env.example` to `.env` and update values as needed.
2. Build and start services:
   ```bash
   docker compose up -d --build
   ```
3. API runs on `http://localhost:${HOST_FORWARD_APP_PORT:-8010}` using `daphne` (`app.asgi:application`).

Container startup behavior:
- `api` waits for Postgres + Redis, runs migrations, then starts Daphne.
- `collectstatic` is skipped by default.
- Set `RUN_COLLECTSTATIC=1` to run `collectstatic` on startup.

### Option B: Local (Python + services)
Prereqs:
- Python 3.13
- PostgreSQL 14+ (matches `django.db.backends.postgresql`)
- Redis 7+
- Meilisearch 1.7+
- System packages (Linux): `libmagic1` (for `python-magic`)

Install dependencies and run:
```bash
cp .env.example .env
uv sync
python manage.py migrate
python manage.py runserver 0.0.0.0:8000
```

Start Redis and PostgreSQL locally, then run Meilisearch:
```bash
meilisearch --master-key "YOUR_MASTER_KEY" --env production
```

Notes:
- Set `MEILI_MASTER_KEY` in `.env` to match the Meilisearch command.
- If you use a non-default Postgres port or credentials, update `DEF_DB_*` in `.env`.

## Package README upkeep
Each domain package has its own `README.md` describing responsibilities and key modules.

Run this at the end of each development day:
```bash
python .scripts/update_package_readmes.py
```

This refreshes:
- `Last updated` date in each package README
- A `Recent Changes (Last 24 Hours)` list for each package from git history

After running, review and adjust package descriptions when ownership or behavior changes.

## Environment variables
Start from `.env.example` and update as needed:
- `DEBUG`: Django debug flag.
- `SECRET_KEY`: Django secret key (generate a new one).
- `ALLOWED_HOSTS`: Comma-separated hostnames.
- `DEF_DB_HOST`: Database host (local or docker service name).
- `DEF_DB_NAME`: Database name.
- `DEF_DB_USER`: Database user.
- `DEF_DB_PASSWORD`: Database password.
- `DEF_DB_PORT`: Database port (default 5432).
- `MEILI_ENV`: Meilisearch environment (`development` or `production`).
- `MEILI_MASTER_KEY`: Meilisearch master key (keep in sync with the Meilisearch command).
- `AWS_ACCESS_KEY_ID`: S3-compatible access key (optional).
- `AWS_SECRET_ACCESS_KEY`: S3-compatible secret key (optional).
- `AWS_STORAGE_BUCKET_NAME`: Bucket name (optional).
- `AWS_S3_REGION_NAME`: S3 region (optional).
- `AWS_S3_ENDPOINT_URL`: S3 endpoint URL (optional).
- `ENABLED_VL_LOGGING`: Enable VictoriaLogs (`0` or `1`).
- `VICTORIA_LOG_NET`: VictoriaLogs URL.
- `SLACK_CLIENT_ID`: Slack app client ID (optional).
- `SLACK_CLIENT_SECRET`: Slack app client secret (optional).
- `SLACK_REDIRECT_URI`: Slack OAuth redirect URL (optional).
- `SLACK_ENCRYPTION_KEY`: Slack encryption key (optional).
- `OPENAI_API_KEY`: OpenAI API key (optional).
- `EMAIL_BACKEND`: Django email backend.
- `EMAIL_HOST`: SMTP host.
- `EMAIL_PORT`: SMTP port.
- `EMAIL_USE_TLS`: Use TLS (`True/False`).
- `EMAIL_USE_SSL`: Use SSL (`True/False`).
- `EMAIL_HOST_USER`: SMTP username.
- `EMAIL_HOST_PASSWORD`: SMTP password.
- `DEFAULT_FROM_EMAIL`: Default from address.
- `HOST_FORWARD_DB_PORT`: Docker DB host port (optional).
- `HOST_FORWARD_APP_PORT`: Docker app host port (optional).
- `APPLICATION_DOMAIN`: App domain (used by docker labels/config).
- `SHOPIFY_APP_SECRET_KEY`: Shopify app secret (optional).
- `SHOPIFY_APP_CLIENT_ID`: Shopify app client ID (optional).
- `SHOPIFY_APP_INVENTORY_CALLBACK_BASEURL`: Shopify inventory callback base URL (optional).

# Glossary:
    -Design Asset: A file or resource used in the design process. Examples include images, videos, and fonts.
    -File Embedding: A representation of a file that includes metadata such as tags, description, and type.
