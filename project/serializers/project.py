from django.core.validators import FileExtensionValidator
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer

from project.constants import ProjectStatusChoices
from project.models import (
    Project,
    ProjectAsset,
    ProjectProposal,
    ProjectStatusTracking,
)
from project.serializers.catalog import (
    DecorationMethodSerializer,
    DeliveryMethodSerializer,
    MerchItemSerializer,
    MerchSizeOptionSerializer,
    WorkTypeSerializer,
)
from user.serializers import MiniUserSerializer
from user.constants import UserRoleChoices


class ProjectMiniSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = [
            "id",
            "code",
            "name",
            "status",
        ]


class ProjectProposalPlainSerializer(BaseModelSerializer):
    """
    Plain serializer for ProjectProposal to be used inside ProjectSerializer
    """

    class Meta:
        model = ProjectProposal
        exclude = ["project"]


class ProjectProposalSerializer(BaseModelSerializer):
    representor_serializers = {"project": ProjectMiniSerializer}

    class Meta:
        model = ProjectProposal
        fields = "__all__"


class ProjectSerializer(BaseModelSerializer):
    count_action_required = serializers.IntegerField(read_only=True)
    proposal = ProjectProposalPlainSerializer(read_only=True)
    task_summary = serializers.JSONField(read_only=True)
    representor_serializers = {
        "client": MiniUserSerializer,
    }

    class Meta:
        model = Project
        fields = "__all__"
        read_only_fields = [
            "pending_at",
            "owner_approved_at",
            "in_progress_at",
            "review_at",
            "revision_at",
            "approved_at",
            "completed_at",
            "cancelled_at",
            "status",
        ]
        # extra_kwargs = {
        #     "pending_at": {"read_only": True},
        #     "owner_approved_at": {"read_only": True},
        #     "in_progress_at": {"read_only": True},
        #     "review_at": {"read_only": True},
        #     "revision_at": {"read_only": True},
        #     "approved_at": {"read_only": True},
        #     "completed_at": {"read_only": True},
        #     "cancelled_at": {"read_only": True},
        #     "status": {"read_only": True},
        # }


class MerchandiseOrderSerializer(ProjectSerializer):
    pass


class ProjectStatusUpdateSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = ["status"]

    def validate_status(self, value):
        instance: Project | None = self.instance
        if not instance:  # if it's a create operation
            return value

        allowed_statuses_for_role = {
            UserRoleChoices.CLIENT: [
                ProjectStatusChoices.PENDING,
                ProjectStatusChoices.REVISION,
                ProjectStatusChoices.APPROVED,
            ],
            UserRoleChoices.OWNER: [
                ProjectStatusChoices.PENDING,
                ProjectStatusChoices.ON_HOLD,
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.CANCELLED,
            ],
            UserRoleChoices.PROJECT_MANAGER: [
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.ON_HOLD,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.COMPLETED,
            ],
        }
        status_prerequisites = {
            ProjectStatusChoices.IN_PROGRESS: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
            ],
            ProjectStatusChoices.ON_HOLD: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
            ],
            ProjectStatusChoices.REVIEW: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
            ],
            ProjectStatusChoices.REVISION: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
            ],
            ProjectStatusChoices.APPROVED: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
            ],
            ProjectStatusChoices.COMPLETED: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.APPROVED,
            ],
        }

        if value != instance._old_status:
            if role := self.context["request"].user.role:
                if (
                    role in allowed_statuses_for_role
                    and value not in allowed_statuses_for_role[role]
                ):
                    raise serializers.ValidationError(
                        "You dont have the permission to set this status."
                    )
            if value in status_prerequisites and not all(
                [
                    getattr(instance, f"{status}_at")
                    for status in status_prerequisites[value]
                ]
            ):
                raise serializers.ValidationError(
                    f"Sorry, you cannot set this status until all {', '.join(status_prerequisites[value])} statuses have been completed."
                )

        return value


class ProjectAssetSerializer(BaseModelSerializer):
    class Meta:
        model = ProjectAsset
        fields = "__all__"


class ProjectCalendarSerializer(BaseModelSerializer):
    """
    Lightweight serializer for calendar view with essential project information.
    Shows estimated delivery dates, completion status, and overdue flag.
    """

    client = MiniUserSerializer(read_only=True)
    is_overdue = serializers.SerializerMethodField()
    order_status = serializers.SerializerMethodField()
    order_confirmed = serializers.SerializerMethodField()
    display_date = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = [
            "id",
            "code",
            "name",
            "status",
            "order_status",
            "order_confirmed",
            "est_end_date",
            "completed_at",
            "start_date",
            "desired_due_date",
            "owner_approved_at",
            "priority",
            "client",
            "is_overdue",
            "display_date",
        ]

    def get_order_status(self, obj):
        if obj.status in [ProjectStatusChoices.COMPLETED, ProjectStatusChoices.CANCELLED, ProjectStatusChoices.ARCHIVED]:
            return "Completed"
        return "Ongoing"

    def get_is_overdue(self, obj):
        """
        Check if project is overdue:
        - Must have an estimated end date
        - Must not be completed/cancelled/archived
        - Current date must be past the estimated end date
        """
        from django.utils import timezone

        if not obj.est_end_date:
            return False

        if obj.status in [
            ProjectStatusChoices.COMPLETED,
            ProjectStatusChoices.CANCELLED,
            ProjectStatusChoices.ARCHIVED,
        ]:
            return False

        return timezone.now().date() > obj.est_end_date

    def get_order_confirmed(self, obj):
        """
        Returns True if order is confirmed (not in PENDING, CANCELLED, or ARCHIVED status).
        This indicates the project has been approved and is in execution phase.
        """
        return obj.status not in [
            ProjectStatusChoices.PENDING,
            ProjectStatusChoices.CANCELLED,
            ProjectStatusChoices.ARCHIVED,
        ]

    def get_display_date(self, obj):
        """
        Returns the date to display this project on the calendar.
        For completed projects: use completed_at date
        For active projects: use est_end_date or desired_due_date
        """
        if obj.status == ProjectStatusChoices.COMPLETED and obj.completed_at:
            return obj.completed_at.date()
        return obj.est_end_date or obj.desired_due_date


class ProjectStatusTrackingSerializer(BaseModelSerializer):
    """
    Serializer for project status timeline showing status changes with timestamps.
    """
    old_status_display = serializers.CharField(source='get_old_status_display', read_only=True)
    new_status_display = serializers.CharField(source='get_new_status_display', read_only=True)

    class Meta:
        model = ProjectStatusTracking
        fields = [
            "id",
            "project",
            "old_status",
            "old_status_display",
            "new_status",
            "new_status_display",
            "comment",
            "created_at",
            "updated_at",
        ]
