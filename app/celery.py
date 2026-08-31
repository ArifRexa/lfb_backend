from __future__ import absolute_import, unicode_literals
import logging
import os
from celery import Celery, current_app
from celery.signals import setup_logging, worker_process_init, worker_ready

# set the default Django settings module for the 'celery' program.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app.settings")

# Need to import Django here to ensure apps are loaded before importing models
import django
django.setup()

logger = logging.getLogger(__name__)

app = Celery("app")
app.config_from_object("django.conf:settings", namespace="CELERY")

# Load task modules from all registered Django app configs.
app.autodiscover_tasks()

# Manually load tasks from non-Django modules
extra_task_modules = [
    "ai_agents.tasks",
    "ai_agents.vault.tasks",
    "project.tasks",
    "purchase_order.tasks",
    "quoting.tasks",
]

for module in extra_task_modules:
    try:
        __import__(module)
    except ImportError:
        logger.warning(f"Could not import {module}")


@worker_process_init.connect
def _configure_langsmith_for_worker(**kwargs):
    try:
        from ai_agents.observability import configure_langsmith

        configure_langsmith()
    except Exception:
        logger.exception("Failed to configure LangSmith in Celery worker")


def is_celery_running():
    try:
        i = current_app.control.inspect()
        ping_result = i.ping()  # Returns dict if workers alive
        return bool(ping_result)
    except Exception:
        return False
