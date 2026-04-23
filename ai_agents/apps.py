from django.apps import AppConfig


class AiAgentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ai_agents"
    verbose_name = "AI Agents"

    def ready(self):
        pass
        # import ai_agents.signals  # noqa: F401
