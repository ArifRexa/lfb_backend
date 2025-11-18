from django.core.validators import FileExtensionValidator
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer

from project.constants import ProjectStatusChoices
from project.models import (
    Project,
    ProjectAsset,
    ProjectMerchItemSize,
    ProjectProposal,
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


class ProjectMerchItemSizeSerializer(BaseModelSerializer):
    representor_serializers = {
        "size_option": MerchSizeOptionSerializer,
    }

    class Meta:
        model = ProjectMerchItemSize
        exclude = ["project"]


class ProjectSerializer(BaseModelSerializer):
    count_action_required = serializers.IntegerField(read_only=True)
    sizes = ProjectMerchItemSizeSerializer(many=True, required=False, write_only=True)
    proposal = ProjectProposalPlainSerializer(read_only=True)
    task_summary = serializers.JSONField(read_only=True)
    representor_serializers = {
        "work_type": WorkTypeSerializer,
        "decoration_method": DecorationMethodSerializer,
        "client": MiniUserSerializer,
        "merch_item": MerchItemSerializer,
        "delivery_method": DeliveryMethodSerializer,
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

    def create(self, validated_data):
        sizes_data = validated_data.pop("sizes", [])
        merch_sizes_to_create = []
        project = super().create(validated_data)
        for size_data in sizes_data:
            merch_sizes_to_create.append(
                ProjectMerchItemSize(project=project, **size_data)
            )
        _sizes = ProjectMerchItemSize.objects.bulk_create(merch_sizes_to_create)
        project._sizes = _sizes
        return project

    def update(self, instance, validated_data):
        sizes_data = validated_data.pop("sizes", None)
        project = super().update(instance, validated_data)
        if sizes_data is None:
            return project

        existing_sizes = {
            size.size_option_id: size
            for size in ProjectMerchItemSize.objects.filter(project=project)
        }

        normalized_sizes: dict[int, dict] = {}
        for size_data in sizes_data:
            option = size_data["size_option"]
            normalized_sizes[option.id] = {
                "size_option": option,
                "quantity": size_data.get("quantity", 1),
            }

        to_update: list[ProjectMerchItemSize] = []
        to_create: list[ProjectMerchItemSize] = []
        current_sizes: list[ProjectMerchItemSize] = []

        for option_id, data in normalized_sizes.items():
            if option_id in existing_sizes:
                size_obj = existing_sizes.pop(option_id)
                if size_obj.quantity != data["quantity"]:
                    size_obj.quantity = data["quantity"]
                    to_update.append(size_obj)
                current_sizes.append(size_obj)
            else:
                new_size = ProjectMerchItemSize(
                    project=project,
                    size_option=data["size_option"],
                    quantity=data["quantity"],
                )
                to_create.append(new_size)

        if to_update:
            ProjectMerchItemSize.objects.bulk_update(to_update, ["quantity"])
        created_sizes = (
            ProjectMerchItemSize.objects.bulk_create(to_create) if to_create else []
        )

        if existing_sizes:
            ProjectMerchItemSize.objects.filter(
                id__in=[size.id for size in existing_sizes.values()]
            ).delete()

        project._sizes = current_sizes + created_sizes
        return project

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["sizes"] = (
            ProjectMerchItemSizeSerializer(instance._sizes, many=True).data
            if hasattr(instance, "_sizes")
            else ProjectMerchItemSizeSerializer(instance.sizes.all(), many=True).data
        )
        return data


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


class ProjectTaskImportSerializer(serializers.Serializer):
    file = serializers.FileField(
        validators=[FileExtensionValidator(allowed_extensions=["xlsx"])]
    )
    dry_run = serializers.BooleanField(default=False)
    limit = serializers.IntegerField(required=False, min_value=1)
    project_name = serializers.CharField(required=False, max_length=255)
    sheet_name = serializers.CharField(required=False, max_length=255)
