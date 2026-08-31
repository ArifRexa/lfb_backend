import logging

from django.apps import AppConfig

logger = logging.getLogger(__name__)


class AiAgentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ai_agents"
    verbose_name = "AI Agents"

    def ready(self):
        try:
            from ai_agents.observability import configure_langsmith

            configure_langsmith()
        except Exception:
            logger.exception("Failed to configure LangSmith observability")

        try:
            import ai_agents.signals  # noqa: F401
        except Exception:
            logger.exception("Failed to import ai_agents.signals")

        try:
            from ai_agents.services.badge_rules import validate_rules_schema
            validate_rules_schema()
        except Exception:
            logger.exception("Badge rules schema validation crashed")
