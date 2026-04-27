# `app` package

Holds the global Django project configuration and shared app-wide infrastructure.

## What This Package Owns
- Settings, URL routing, ASGI/WSGI entry points, and Celery bootstrap
- Cross-cutting middleware, constants, and reusable utility mixins
- Core service wiring used by all domain apps

## Key Modules
- `settings.py`
- `urls.py`
- `celery.py`
- `middlewares.py`
- `utils/`

## Recent Changes (Last 24 Hours)
- `app/settings.py`

## Daily Maintenance
- Run `python .scripts/update_package_readmes.py` at the end of each development day.
- Review the recent change list above and update this document if responsibilities changed.

## Team Notes
<!-- TEAM_NOTES:START -->
- Add package-specific caveats, TODOs, and ownership notes here.
<!-- TEAM_NOTES:END -->

Last updated: 2026-04-24

<!-- AUTO:START -->
## Recent Changes (Last 24 Hours)
- `app/settings.py`

Last updated: 2026-04-24
<!-- AUTO:END -->
