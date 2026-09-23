from django.contrib.auth.hashers import make_password
from django.core.validators import FileExtensionValidator
from django.utils import timezone
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from library.serializers import AssetSerializer
from project.constants import ProjectStatusChoices
from project.models import (
    Project,
    ProjectAsset,
    ProjectProposal,
    ProjectStatusTracking,
    Task,
)
from project.models.project import ProjectAdditionalFee, ProjectMerchItem
from project.serializers.catalog import (
    DecorationMethodSerializer,
    DeliveryMethodSerializer,
    MerchItemSerializer,
    WorkTypeSerializer,
)
from quoting.models import Quote
from user.constants import UserRoleChoices
from user.serializers import MiniUserSerializer


class ProjectMiniSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = [
            "id",
            "code",
            "name",
            "status",
        ]


class ProjectClientAttentionTaskSerializer(BaseModelSerializer):
    item_type = serializers.SerializerMethodField()
    id = serializers.SerializerMethodField()
    task_id = serializers.IntegerField(source="id", read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    title = serializers.CharField(source="name", read_only=True)
    created_date = serializers.DateTimeField(source="created_at", read_only=True)
    due_date = serializers.SerializerMethodField()
    has_passed_due_date = serializers.SerializerMethodField()
    destination = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = [
            "item_type",
            "id",
            "task_id",
            "project_id",
            "project_name",
            "title",
            "status",
            "created_date",
            "due_date",
            "has_passed_due_date",
            "destination",
        ]

    def get_item_type(self, obj):
        return "review_designs"

    def get_id(self, obj):
        return f"task-{obj.id}"

    def get_due_date(self, obj):
        return timezone.localtime(obj.due_at).date() if obj.due_at else None

    def get_has_passed_due_date(self, obj):
        due_date = self.get_due_date(obj)
        today = self.context.get("today") or timezone.localdate()
        return bool(due_date and due_date < today)

    def get_destination(self, obj):
        return {
            "type": "design_review",
            "project_id": obj.project_id,
            "task_id": obj.id,
        }


class ProjectClientAttentionQuoteSerializer(BaseModelSerializer):
    item_type = serializers.SerializerMethodField()
    id = serializers.SerializerMethodField()
    quote_id = serializers.IntegerField(source="id", read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    title = serializers.SerializerMethodField()
    created_date = serializers.DateTimeField(source="created_at", read_only=True)
    due_date = serializers.DateField(source="expiry_date", read_only=True)
    has_passed_due_date = serializers.SerializerMethodField()
    destination = serializers.SerializerMethodField()

    class Meta:
        model = Quote
        fields = [
            "item_type",
            "id",
            "quote_id",
            "project_id",
            "project_name",
            "title",
            "status",
            "created_date",
            "due_date",
            "has_passed_due_date",
            "destination",
        ]

    def get_item_type(self, obj):
        return "approve_quote"

    def get_id(self, obj):
        return f"quote-{obj.id}"

    def get_title(self, obj):
        return obj.title or obj.code

    def get_has_passed_due_date(self, obj):
        today = self.context.get("today") or timezone.localdate()
        return bool(obj.expiry_date and obj.expiry_date < today)

    def get_destination(self, obj):
        return {
            "type": "quote_approval",
            "project_id": obj.project_id,
            "quote_id": obj.id,
        }


class ProjectNeedAttentionOfClientSerializer(serializers.Serializer):
    project_id = serializers.IntegerField()
    project_name = serializers.CharField()
    count = serializers.IntegerField()
    items = serializers.ListField(child=serializers.DictField())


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
    representor_serializers = {
        "merch_item": MerchItemSerializer,
        "decoration_method": DecorationMethodSerializer,
    }

    class Meta:
        model = ProjectMerchItem
        exclude = ["project"]


class ProjectSerializer(BaseModelSerializer):
    count_action_required = serializers.IntegerField(read_only=True)
    proposal = ProjectProposalPlainSerializer(read_only=True)
    task_summary = serializers.JSONField(read_only=True)
    merch_items = ProjectMerchItemSerializer(many=True, required=False)
    display_image = serializers.URLField(read_only=True)

    @property
    def representor_serializers(self):
        from project.serializers.project_stage import ProjectStageSerializer

        return {
            "current_stage": ProjectStageSerializer,
            "client": MiniUserSerializer,
            "delivery_method": DeliveryMethodSerializer,
            "work_type": WorkTypeSerializer,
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
            "revenue_type",
        ]

    def validate_client(self, value):
        """
        only for create operations
            if the requesting user is a client, set the client to the requesting user
            if the requesting user is a company admin or manager, and the client is not set, raise a validation error
        """
        if self.instance is not None:
            return value
        user = getattr(self.context.get("request"), "user", None)
        role = getattr(user, "role", None)
        if role == UserRoleChoices.CLIENT:
            return user
        if (
            role in (UserRoleChoices.COMPANY_ADMIN, UserRoleChoices.COMPANY_MANAGER)
            and value is None
        ):
            raise serializers.ValidationError("This field is required.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance is not None or "client" in attrs:
            return attrs
        user = getattr(self.context.get("request"), "user", None)
        role = getattr(user, "role", None)
        if role == UserRoleChoices.CLIENT:
            attrs["client"] = user
        elif role in (UserRoleChoices.COMPANY_ADMIN, UserRoleChoices.COMPANY_MANAGER):
            raise serializers.ValidationError({"client": "This field is required."})
        return attrs

    def create(self, validated_data):
        merch_items_data = validated_data.pop("merch_items", [])
        project = super().create(validated_data)
        if merch_items_data:
            self._sync_merch_items(project, merch_items_data)
        return project

    def update(self, instance, validated_data):
        merch_items_data = validated_data.pop("merch_items", serializers.empty)
        project = super().update(instance, validated_data)
        if merch_items_data is not serializers.empty:
            self._sync_merch_items(project, merch_items_data or [])
        return project

    def _sync_merch_items(
        self,
        project: Project,
        merch_items_data: list[dict],
    ) -> None:
        existing_items = {item.id: item for item in project.merch_items.all()}
        retained_ids: set[int] = set()
        new_items: list[ProjectMerchItem] = []

        for item_data in merch_items_data:
            payload = dict(item_data)
            item_id = payload.pop("id", None)

            if item_id and item_id in existing_items:
                merch_instance = existing_items[item_id]
                retained_ids.add(item_id)
                self._update_instance_fields(merch_instance, payload)
                continue

            new_items.append(ProjectMerchItem(project=project, **payload))

        if new_items:
            ProjectMerchItem.objects.bulk_create(new_items)

        obsolete_ids = [pk for pk in existing_items.keys() if pk not in retained_ids]
        if obsolete_ids:
            ProjectMerchItem.objects.filter(id__in=obsolete_ids).delete()

    @staticmethod
    def _update_instance_fields(instance: ProjectMerchItem, payload: dict) -> None:
        dirty_fields: list[str] = []
        for field, value in payload.items():
            if getattr(instance, field) != value:
                setattr(instance, field, value)
                dirty_fields.append(field)
        if dirty_fields:
            instance.save(update_fields=dirty_fields)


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
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.ON_HOLD,
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.COMPLETED,
                ProjectStatusChoices.CANCELLED,
                ProjectStatusChoices.ARCHIVED,
                ProjectStatusChoices.REVISION,
                ProjectStatusChoices.APPROVED,
                ProjectStatusChoices.BILLABLE,
                ProjectStatusChoices.BILLED,
            ],
            UserRoleChoices.PROJECT_MANAGER: [
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.ON_HOLD,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.COMPLETED,
                ProjectStatusChoices.ARCHIVED,
                ProjectStatusChoices.BILLABLE,
                ProjectStatusChoices.BILLED,
                # ProjectStatusChoices.PAID,
            ],
        }
        # status_prerequisites = {
        #     ProjectStatusChoices.IN_PROGRESS: [
        #         ProjectStatusChoices.APPROVED_BY_OWNER,
        #     ],
        #     ProjectStatusChoices.ON_HOLD: [
        #         ProjectStatusChoices.APPROVED_BY_OWNER,
        #     ],
        #     ProjectStatusChoices.REVIEW: [
        #         ProjectStatusChoices.APPROVED_BY_OWNER,
        #         ProjectStatusChoices.IN_PROGRESS,
        #     ],
        #     ProjectStatusChoices.REVISION: [
        #         ProjectStatusChoices.APPROVED_BY_OWNER,
        #         ProjectStatusChoices.IN_PROGRESS,
        #         ProjectStatusChoices.REVIEW,
        #     ],
        #     ProjectStatusChoices.APPROVED: [
        #         ProjectStatusChoices.APPROVED_BY_OWNER,
        #         ProjectStatusChoices.IN_PROGRESS,
        #         ProjectStatusChoices.REVIEW,
        #     ],
        #     ProjectStatusChoices.COMPLETED: [
        #         ProjectStatusChoices.APPROVED_BY_OWNER,
        #         ProjectStatusChoices.IN_PROGRESS,
        #         ProjectStatusChoices.REVIEW,
        #         ProjectStatusChoices.APPROVED,
        #     ],
        # }

        _forward_stages = {
            ProjectStatusChoices.IN_PROGRESS,
            ProjectStatusChoices.REVIEW,
            ProjectStatusChoices.APPROVED,
            ProjectStatusChoices.COMPLETED,
            ProjectStatusChoices.BILLABLE,
            ProjectStatusChoices.BILLED,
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

            # if value in _forward_stages:
            #     from ai_agents.services.badge_rules import BadgeRulesEngine
            #     engine = BadgeRulesEngine()
            #     if not engine.can_advance_stage(instance):
            #         blocking = engine.get_blocking_badges(instance)
            #         descriptions = "; ".join(b.description for b in blocking[:3])
            #         raise serializers.ValidationError(
            #             f"Cannot advance stage — {len(blocking)} blocking badge(s) must be resolved first: {descriptions}"
            #         )

            # if value in status_prerequisites and not all(
            #     [
            #         getattr(instance, f"{status}_at")
            #         for status in status_prerequisites[value]
            #     ]
            # ):
            #     raise serializers.ValidationError(
            #         f"Sorry, you cannot set this status until all {', '.join(status_prerequisites[value])} statuses have been completed."
            #     )

        return value


class ProjectAssetSerializer(BaseModelSerializer):
    representor_serializers = {"asset": AssetSerializer}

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
        if obj.status in [
            ProjectStatusChoices.COMPLETED,
            ProjectStatusChoices.CANCELLED,
            ProjectStatusChoices.ARCHIVED,
        ]:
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

    old_status_display = serializers.CharField(
        source="get_old_status_display", read_only=True
    )
    new_status_display = serializers.CharField(
        source="get_new_status_display", read_only=True
    )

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


class ProjectMiniSerializer(BaseModelSerializer):
    client = MiniUserSerializer(read_only=True)

    class Meta:
        model = Project
        fields = ["id", "code", "name", "status", "client"]


class OnlyProjectDetailsMiniSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = ["id", "code", "name", "status"]


class UploadAsanaProjectSerializer(serializers.Serializer):
    client_name = serializers.CharField(max_length=255, required=False)
    client_email = serializers.EmailField()
    project_name = serializers.CharField(max_length=255, required=False)
    file = serializers.FileField(
        validators=[FileExtensionValidator(allowed_extensions=["xlsx"])]
    )

    def create(self, validated_data):
        from project.utils.excel_import import import_asana_excel
        from user.models import ClientUser

        file = validated_data["file"]
        project_name = validated_data.get("project_name") or file.name.rsplit(".", 1)[
            0
        ].replace("_", " ")

        client_email = validated_data["client_email"]
        client, _ = ClientUser.objects.get_or_create(
            email=client_email,
            defaults={
                "name": validated_data.get("client_name") or client_email.split("@")[0],
                "username": client_email.split("@")[0].replace(".", "_"),
                "password": make_password("Password123"),
            },
        )

        project, _ = Project.objects.get_or_create(
            name=project_name,
            client=client,
            defaults={"status": ProjectStatusChoices.APPROVED_BY_OWNER},
        )
        import_asana_excel(file_path=file, project=project)
        return project


class ProjectAdditionalFeeSerializer(BaseModelSerializer):
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=3, normalize_output=True
    )

    class Meta:
        model = ProjectAdditionalFee
        fields = "__all__"


class ProjectOrderRowSerializer(serializers.Serializer):
    id = serializers.IntegerField(min_value=1)
    order = serializers.IntegerField(min_value=0)
