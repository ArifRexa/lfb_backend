"""
Fireflies user config and participant alias models.
"""

from django.db import models
from app.utils.mixins.models import ModelMixin


class FirefliesUserConfig(ModelMixin):
    """
    Per-user configuration for Fireflies meeting intake routing.

    Multi-client users (e.g. Andy) get an intake badge before action items
    are extracted. Single-client users (e.g. Michael) skip intake and meetings
    auto-assign to their default project.
    """

    user = models.OneToOneField(
        "user.User",
        on_delete=models.CASCADE,
        related_name="fireflies_config",
        help_text="Scout user this config applies to",
    )
    needs_intake = models.BooleanField(
        default=False,
        help_text="Show intake badge before extracting action items",
    )
    default_project = models.ForeignKey(
        "project.Project",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Auto-assign meetings here when intake is skipped",
    )

    class Meta:
        db_table = "integration_fireflies_user_config"
        verbose_name = "Fireflies User Config"
        verbose_name_plural = "Fireflies User Configs"

    def __str__(self):
        return f"Fireflies config: {self.user}"


class ParticipantAlias(ModelMixin):
    """
    Maps Fireflies speech-to-text name errors to Scout users.

    Fireflies identifies people by name from the transcript, which regularly
    produces errors. This table pre-populates known aliases so participant
    matching works despite transcription mistakes.
    """

    alias = models.CharField(
        max_length=100,
        unique=True,
        help_text="Name as it appears in Fireflies transcript (e.g. 'Yemen', 'Timmy')",
    )
    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="fireflies_aliases",
        help_text="The correct Scout user this alias maps to",
    )

    class Meta:
        db_table = "integration_participant_aliases"
        verbose_name = "Participant Alias"
        verbose_name_plural = "Participant Aliases"

    def __str__(self):
        return f"{self.alias} -> {self.user}"