from django.db import models, transaction
from django.utils import timezone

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
        grouped: dict[int, list[ProjectStage]] = {}
        for obj in objs:
            if not getattr(obj, "project_id", None):
                obj.is_active_stage = False
                continue
            grouped.setdefault(obj.project_id, []).append(obj)

        existing_current = set(
            self.filter(
                project_id__in=grouped.keys(),
                is_active_stage=True,
            ).values_list("project_id", flat=True)
        )
        projects_to_clear: list[int] = []
        for project_id, group in grouped.items():
            flagged = [obj for obj in group if obj.is_active_stage]
            if project_id in existing_current and not flagged:
                for obj in group:
                    obj.is_active_stage = False
                continue
            chosen = min(
                flagged or group,
                key=lambda obj: (obj.ordering or 0,),
            )
            for obj in group:
                obj.is_active_stage = obj is chosen
            if project_id in existing_current:
                projects_to_clear.append(project_id)

        with transaction.atomic():
            if projects_to_clear:
                self.filter(
                    project_id__in=projects_to_clear,
                    is_active_stage=True,
                ).update(is_active_stage=False)
            created = super().bulk_create(
                objs,
                batch_size,
                ignore_conflicts,
                update_conflicts,
                update_fields,
                unique_fields,
            )
            current_projects: list[Project] = []
            for obj in created:
                if obj.project_id and obj.is_active_stage:
                    obj.project.current_stage = obj
                    current_projects.append(obj.project)
            if current_projects:
                Project.objects.bulk_update(current_projects, ["current_stage"])
        return created

    def bulk_update(self, objs, fields, batch_size=None) -> int:
        objs = list(objs)
        fields = list(fields)
        if not objs or not fields:
            return 0

        now = timezone.now()
        if "updated_at" not in fields:
            fields.append("updated_at")
        for obj in objs:
            obj.updated_at = now

        original_flags = [obj.is_active_stage for obj in objs]
        for obj in objs:
            if not getattr(obj, "project_id", None):
                obj.is_active_stage = False

        grouped: dict[int, list[ProjectStage]] = {}
        for obj in objs:
            if obj.project_id:
                grouped.setdefault(obj.project_id, []).append(obj)

        chosen_by_project: dict[int, ProjectStage] = {}
        for project_id, group in grouped.items():
            flagged = [obj for obj in group if obj.is_active_stage]
            if not flagged:
                continue
            chosen = min(flagged, key=lambda obj: (obj.ordering or 0,))
            for obj in group:
                obj.is_active_stage = obj is chosen
            chosen_by_project[project_id] = chosen

        if any(
            obj.is_active_stage != original
            for obj, original in zip(objs, original_flags)
        ) and "is_active_stage" not in fields:
            fields.append("is_active_stage")

        with transaction.atomic():
            if chosen_by_project:
                self.filter(
                    project_id__in=chosen_by_project.keys(),
                    is_active_stage=True,
                ).exclude(
                    pk__in=[obj.pk for obj in chosen_by_project.values()]
                ).update(is_active_stage=False)

            updated = super().bulk_update(objs, fields, batch_size=batch_size)

            if chosen_by_project:
                current_projects = []
                for obj in chosen_by_project.values():
                    project = Project(pk=obj.project_id)
                    project.current_stage = obj
                    current_projects.append(project)
                Project.objects.bulk_update(current_projects, ["current_stage"])
        return updated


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
    start_date = models.DateField(
        null=True,
        blank=True,
        help_text="Start date for this stage.",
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
        with transaction.atomic():
            if self.project_id and not self.pk:
                has_current = ProjectStage.objects.filter(
                    project_id=self.project_id,
                    is_active_stage=True,
                ).exists()
                if not has_current:
                    self.is_active_stage = True
            if self.project_id and self.is_active_stage:
                ProjectStage.objects.filter(
                    project_id=self.project_id,
                    is_active_stage=True,
                ).exclude(pk=self.pk).update(is_active_stage=False)
            saved = super().save(*args, **kwargs)
            if self.project_id and self.is_active_stage:
                Project.objects.filter(pk=self.project_id).update(current_stage=self)
            return saved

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
