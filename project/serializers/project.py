from django.conf.locale import fi
from django.core.validators import FileExtensionValidator
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer

from project.constants import ProjectStatusChoices
from project.models import (
    Project,
    ProjectAsset,
    ProjectProposal,
)
from project.models.project import ProjectMerchItem
from project.serializers.catalog import (
    DecorationMethodSerializer,
    MerchItemSerializer,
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


class ProjectMerchItemSerializer(BaseModelSerializer):
    class Meta:
        model = ProjectMerchItem
        exclude = ["project"]


class ProjectSerializer(BaseModelSerializer):
    count_action_required = serializers.IntegerField(read_only=True)
    proposal = ProjectProposalPlainSerializer(read_only=True)
    task_summary = serializers.JSONField(read_only=True)
    representor_serializers = {
        "client": MiniUserSerializer,
    }
    merch_items = ProjectMerchItemSerializer(many=True, required=False)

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

    def create(self, validated_data):
        merch_items_data = validated_data.pop("merch_items", [])
        project = super().create(validated_data)
        create_merch_items = []
        for merch_item_data in merch_items_data:
            create_merch_items.append(project=project, **merch_item_data)
        ProjectMerchItem.objects.bulk_create(create_merch_items)
        return project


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
