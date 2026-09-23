from django.db import models

from app.utils.mixins.models import ModelManager, NameModelMixin
from project.models import Project, WorkType


class ProjectStageManager(ModelManager):
    def bulk_create(
        self,
        objs,
        batch_size=None,
        ignore_conflicts=False,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    ) -> list["ProjectStage"]:
        to_set_project_stages: list[Project] = []
        for obj in objs:
            if obj.project and obj.is_active_stage:
                obj.project.current_stage = obj
                to_set_project_stages.append(obj.project)
        created = super().bulk_create(
            objs,
            batch_size,
            ignore_conflicts,
            update_conflicts,
            update_fields,
            unique_fields,
        )
        Project.objects.bulk_update(to_set_project_stages, ["current_stage"])
        return created


class ProjectStage(NameModelMixin):
    """
    Ordered client-facing progress step (Scout tracker).

    Dual-purpose: belongs to either a template (blueprint) or a project (live copy).
    Exactly one of `template` / `project` must be set.

    System stages map to ProjectSystemStageChoices; custom ("Added") stages are
    moved by LFB by hand (manual_status / remind_days) and only live on projects.
    """

    objects = ProjectStageManager()

    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="stages",
        help_text="Set when this row is a live stage on a project.",
    )
    is_active_stage = models.BooleanField(
        default=False,
        help_text="If False, the stage is not active and will not be shown to the client.",
    )
    is_shown = models.BooleanField(
        default=True,
        help_text="If False, hidden from the client view (staff still see it).",
    )
    ordering = models.PositiveIntegerField(
        default=0,
        help_text="Sequence in the progress bar / stage list.",
    )
    remind_days = models.PositiveSmallIntegerField(
        default=0,
        help_text="Custom stages only: remind owner after N days with no move (0 = don't remind).",
    )
    estimated_at = models.DateField(
        null=True,
        blank=True,
        help_text="Estimated date for this step (Scout dates[key] / Est. …).",
    )
    reached_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the project entered this stage (project stages only).",
    )

    def save(self, *args, **kwargs):
        if self.project and self.is_active_stage:
            self.project.current_stage = self
            self.project.save()
        return super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "is_active_stage"],
                name="unique_project_active_stage",
                condition=models.Q(is_active_stage=True),
            )
        ]


class ProjectStageTemplate(NameModelMixin):
    """
    Reusable stage recipe, e.g. "Merch: flags and signage".
    Stage steps live on reverse `stages` via ProjectStage.template.
    """

    description = models.TextField(blank=True, default="")
    work_type = models.ForeignKey(
        WorkType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stage_templates",
        help_text="Optional hint for which work type this template fits.",
    )
    stages = models.ManyToManyField(ProjectStage, related_name="templates", blank=True)
