"""
apps/social/serializers.py

DRF serializers for all S-workstream entities.
"""

from quoting.serializers import UserMiniSerializer

from app.utils.serializers import BaseModelSerializer, representor

from datetime import timedelta

from django.db import transaction
from rest_framework import serializers
from library.serializers import AssetSerializer

from .constants import MAX_SHOOTS_PER_WEEK, PlatformChoices, SocialProviderChoices
from .models import (
    ClientFeed,
    ClientSocialAccount,
    Concept,
    ConceptBatch,
    ContentItem,
    DateChangeRequest,
    MetaAccount,
    MetaPage,
    PerformanceMetric,
    PerformanceReport,
    Shoot,
    ShootChecklistItem,
    ShootCrew,
    StaticDesignBrief,
    TikTokAccount,
)

CONCEPT_STATUS_AT_FIELDS = [
    "raw_idea_at",
    "scoped_at",
    "preview_ready_at",
    "sent_at",
    "selected_at",
    "rejected_at",
    "deferred_at",
    "archived_at",
    "captured_at",
    "deployed_at",
]
BATCH_STATUS_AT_FIELDS = [
    "draft_at",
    "sent_at",
    "client_reviewing_at",
    "finalized_at",
    "revision_requested_at",
]
SHOOT_STATUS_AT_FIELDS = [
    "scheduled_at",
    "in_prep_at",
    "ready_at",
    "captured_at",
    "assets_uploaded_at",
    "completed_at",
    "cancelled_at",
]
CHECKLIST_STATUS_AT_FIELDS = ["pending_at", "completed_at", "skipped_at"]
CONTENT_STATUS_AT_FIELDS = [
    "draft_at",
    "scheduled_status_at",
    "in_production_at",
    "ready_to_deploy_at",
    "pending_client_review_at",
    "deployed_at",
]
REQUEST_STATUS_AT_FIELDS = ["pending_at", "approved_at", "declined_at"]
BRIEF_STATUS_AT_FIELDS = ["queued_at", "in_progress_at", "review_at", "delivered_at"]


class ConceptSerializer(BaseModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    proposed_by_name = serializers.CharField(
        source="proposed_by.get_full_name", read_only=True
    )
    proposed_by = serializers.HiddenField(default=serializers.CurrentUserDefault())
    platforms = serializers.ListField(
        child=serializers.ChoiceField(choices=PlatformChoices.values),
        allow_empty=True,
        required=False,
        default=list,
    )

    representor_serializers = {
        "preview_asset": AssetSerializer,
        "final_asset": AssetSerializer,
    }

    class Meta:
        model = Concept
        fields = "__all__"


class ConceptBatchSerializer(BaseModelSerializer):
    concepts = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Concept.objects.all(),
    )

    representor_serializers = {
        "concepts": representor(ConceptSerializer, many=True),
        "client": representor(UserMiniSerializer),
    }

    class Meta:
        model = ConceptBatch
        fields = "__all__"
        read_only_fields = [*BATCH_STATUS_AT_FIELDS]

    def _upsert_concepts(self, instance, concepts):
        # concepts are not created or deleted, only batch is updated
        if concepts is None:
            return
        instance.concepts.set(concepts)

    @transaction.atomic
    def create(self, validated_data):
        concepts = validated_data.pop("concepts", None)
        instance = super().create(validated_data)
        self._upsert_concepts(instance, concepts)
        return instance


class ShootChecklistItemSerializer(BaseModelSerializer):
    class Meta:
        model = ShootChecklistItem
        fields = [
            "id",
            "ordering",
            "item_type",
            "title",
            "description",
            "status",
            "deadline",
            "docusign_envelope_id",
            *CHECKLIST_STATUS_AT_FIELDS,
        ]
        read_only_fields = CHECKLIST_STATUS_AT_FIELDS


class ShootCrewSerializer(BaseModelSerializer):
    representor_serializers = {
        "user": UserMiniSerializer,
    }

    class Meta:
        model = ShootCrew
        fields = [
            "id",
            "role",
            "user",
        ]


class ShootSerializer(BaseModelSerializer):
    checklist_items = ShootChecklistItemSerializer(
        many=True, required=False, allow_empty=True
    )
    concepts_count = serializers.IntegerField(source="concepts.count", read_only=True)
    crew_summary = serializers.SerializerMethodField()
    prep_progress = serializers.SerializerMethodField()
    crew = ShootCrewSerializer(many=True, required=False, allow_empty=True)
    concepts = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Concept.objects.all(),
        required=False,
        allow_empty=True,
    )

    representor_serializers = {
        "concepts": representor(ConceptSerializer, many=True),
        "client": representor(UserMiniSerializer),
    }

    class Meta:
        model = Shoot
        fields = "__all__"
        read_only_fields = SHOOT_STATUS_AT_FIELDS

    def get_crew_summary(self, obj):
        return [
            {
                "user_id": sc.user_id,
                "name": sc.user.name,
                "role": sc.role,
            }
            for sc in obj.crew.all()
        ]

    def get_prep_progress(self, obj):
        total = obj.checklist_items.count()
        complete = obj.checklist_items.filter(status="completed").count()
        return {"complete": complete, "total": total}

    def _upsert_checklist_items(self, instance, items_data: list | None):
        if items_data is None:
            return
        if items_data == []:
            instance.checklist_items.all().delete()
            return

        existing_items = instance.checklist_items.in_bulk()
        to_update = []
        to_create = []

        for item in items_data:
            item_id = item.get("id")
            if existing_item := existing_items.pop(item_id, None):
                for key, value in item.items():
                    if key == "id":
                        continue
                    setattr(existing_item, key, value)
                to_update.append(existing_item)
            else:
                to_create.append(ShootChecklistItem(**item | {"shoot": instance}))

        ShootChecklistItem.objects.bulk_create(to_create)
        ShootChecklistItem.objects.bulk_update(
            to_update,
            fields=[
                "ordering",
                "item_type",
                "title",
                "description",
                "status",
                "deadline",
                "docusign_envelope_id",
            ],
        )
        ShootChecklistItem.objects.filter(id__in=existing_items.keys()).delete()

    def _upsert_crew(self, instance, crew_data: list | None):
        if crew_data is None:
            return
        if crew_data == []:
            instance.crew.all().delete()
            return

        existing_crew = instance.crew.in_bulk()
        to_update = []
        to_create = []

        for entry in crew_data:
            entry_id = entry.get("id")
            if existing := existing_crew.pop(entry_id, None):
                for key, value in entry.items():
                    if key == "id":
                        continue
                    setattr(existing, key, value)
                to_update.append(existing)
            else:
                to_create.append(ShootCrew(**entry | {"shoot": instance}))

        ShootCrew.objects.bulk_create(to_create)
        ShootCrew.objects.bulk_update(to_update, fields=["user", "role"])
        instance.crew.filter(id__in=existing_crew.keys()).delete()

    def _upsert_concepts(self, instance, concepts):
        if concepts is None:
            return
        instance.concepts.set(concepts)

    @transaction.atomic
    def create(self, validated_data):
        checklist_items = validated_data.pop("checklist_items", None)
        crew = validated_data.pop("crew", None)
        concepts = validated_data.pop("concepts", None)

        shoot = Shoot.objects.create(**validated_data)

        self._upsert_checklist_items(shoot, checklist_items)
        self._upsert_crew(shoot, crew)
        self._upsert_concepts(shoot, concepts)
        return shoot

    @transaction.atomic
    def update(self, instance, validated_data):
        checklist_items = validated_data.pop("checklist_items", None)
        crew = validated_data.pop("crew", None)
        concepts = validated_data.pop("concepts", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        self._upsert_checklist_items(instance, checklist_items)
        self._upsert_crew(instance, crew)
        self._upsert_concepts(instance, concepts)
        return instance

    def validate(self, attrs):
        attrs = super().validate(attrs)

        shoot_date = attrs.get("date") or getattr(self.instance, "date", None)
        if not shoot_date:
            return attrs

        week_start = shoot_date - timedelta(days=shoot_date.weekday())
        week_end = week_start + timedelta(days=6)

        queryset = Shoot.objects.filter(
            date__gte=week_start,
            date__lte=week_end,
        ).exclude(status="cancelled")

        if self.instance:
            queryset = queryset.exclude(pk=self.instance.pk)

        if queryset.count() >= MAX_SHOOTS_PER_WEEK:
            raise serializers.ValidationError(
                {
                    "date": (
                        f"Already at capacity ({MAX_SHOOTS_PER_WEEK} shoots) "
                        f"for the week of {week_start}."
                    )
                }
            )

        return attrs


class ContentItemSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    owner_name = serializers.CharField(source="owner.get_full_name", read_only=True)
    concept_title = serializers.CharField(source="concept.title", read_only=True)

    class Meta:
        model = ContentItem
        fields = [
            "id",
            "client",
            "client_name",
            "concept",
            "concept_title",
            "title",
            "platform",
            "scheduled_at",
            "owner",
            "owner_name",
            "status",
            *CONTENT_STATUS_AT_FIELDS,
            "deployed_asset_url",
            "deployed_platform_id",
            "deliverable_asset_url",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            *CONTENT_STATUS_AT_FIELDS,
            "deployed_asset_url",
            "deployed_platform_id",
            "created_at",
            "updated_at",
        ]


class DateChangeRequestSerializer(serializers.ModelSerializer):
    content_item_title = serializers.CharField(
        source="content_item.title", read_only=True
    )
    client_name = serializers.CharField(
        source="content_item.client.name", read_only=True
    )

    class Meta:
        model = DateChangeRequest
        fields = [
            "id",
            "content_item",
            "content_item_title",
            "client_name",
            "requested_by",
            "requested_by_name",
            "current_date",
            "requested_date",
            "reason",
            "status",
            *REQUEST_STATUS_AT_FIELDS,
            "decision_comment",
            "created_at",
        ]
        read_only_fields = [*REQUEST_STATUS_AT_FIELDS, "created_at"]


class PerformanceMetricSerializer(serializers.ModelSerializer):
    class Meta:
        model = PerformanceMetric
        fields = [
            "id",
            "content_item",
            "captured_at",
            "reach",
            "impressions",
            "engagement_count",
            "engagement_rate",
            "saves",
            "shares",
            "comments",
        ]


class PerformanceReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = PerformanceReport
        fields = [
            "id",
            "client",
            "period_start",
            "period_end",
            "period_type",
            "narrative",
            "strategic_insights",
            "generated_at",
        ]


class StaticDesignBriefSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    assigned_to_name = serializers.CharField(
        source="assigned_to.get_full_name", read_only=True
    )
    requester_name = serializers.CharField(
        source="requester.get_full_name", read_only=True
    )
    parent_concept_title = serializers.CharField(
        source="parent_concept.title", read_only=True
    )
    brand_kit = serializers.SerializerMethodField()

    class Meta:
        model = StaticDesignBrief
        fields = [
            "id",
            "parent_concept",
            "parent_concept_title",
            "client",
            "client_name",
            "title",
            "deliverable_spec",
            "direction",
            "due_date",
            "deploy_date",
            "assigned_to",
            "assigned_to_name",
            "requester",
            "requester_name",
            "status",
            *BRIEF_STATUS_AT_FIELDS,
            "final_asset_url",
            "revision_history",
            "brand_kit",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [*BRIEF_STATUS_AT_FIELDS, "created_at", "updated_at"]

    def get_brand_kit(self, obj):
        return getattr(obj.client, "brand_kit", {})


class ClientFeedSerializer(serializers.ModelSerializer):
    related = serializers.SerializerMethodField()

    class Meta:
        model = ClientFeed
        fields = [
            "id",
            "event_type",
            "title",
            "body",
            "content_type",
            "object_id",
            "related",
            "is_read",
            "created_at",
        ]

    def get_related(self, obj):
        target = obj.related_object
        if target is None:
            return None
        return {
            "app_label": target._meta.app_label,
            "model": target._meta.model_name,
            "id": target.pk,
        }


# === Portal-specific serializers (subset/safe versions) ===


class PortalConceptSerializer(serializers.ModelSerializer):
    """Concept fields safe for client portal exposure."""

    preview_asset = AssetSerializer(read_only=True)
    final_asset = AssetSerializer(read_only=True)
    platforms = serializers.ListField(
        child=serializers.ChoiceField(choices=PlatformChoices.values),
        allow_empty=True,
        required=False,
        default=list,
    )

    class Meta:
        model = Concept
        fields = [
            "id",
            "title",
            "description",
            "format",
            "platforms",
            "preview_asset",
            "final_asset",
            "status",
            "sent_at",
            "selected_at",
            "rejected_at",
            "deferred_at",
        ]
        read_only_fields = ["sent_at", "selected_at", "rejected_at", "deferred_at"]


class PortalContentItemSerializer(serializers.ModelSerializer):
    """ContentItem fields safe for client portal exposure."""

    class Meta:
        model = ContentItem
        fields = [
            "id",
            "title",
            "platform",
            "scheduled_at",
            "status",
            "deployed_at",
            "deployed_asset_url",
        ]
        read_only_fields = ["deployed_at", "deployed_asset_url"]


class DateChangeRequestCreateSerializer(serializers.Serializer):
    """For client-side date change submissions."""

    content_item_id = serializers.IntegerField()
    requested_date = serializers.DateField()
    reason = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    requested_by_name = serializers.CharField(max_length=200)


# === Connected social accounts (Meta + TikTok) ===
#
# These serializers are write-safe: token fields are intentionally
# excluded. Use them as the public face of the connect/list endpoints.


class MetaPageSerializer(serializers.ModelSerializer):
    has_instagram = serializers.BooleanField(read_only=True)

    class Meta:
        model = MetaPage
        fields = [
            "id",
            "page_id",
            "page_name",
            "category",
            "instagram_business_account_id",
            "instagram_username",
            "has_instagram",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class MetaAccountSerializer(serializers.ModelSerializer):
    pages = MetaPageSerializer(many=True, read_only=True)
    client_name = serializers.CharField(source="client.name", read_only=True)
    connected_by_name = serializers.CharField(
        source="connected_by.name", read_only=True, default=""
    )

    class Meta:
        model = MetaAccount
        fields = [
            "id",
            "client",
            "client_name",
            "connected_by",
            "connected_by_name",
            "meta_user_id",
            "meta_user_name",
            "token_expires_at",
            "scopes",
            "last_synced_at",
            "is_active",
            "pages",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class TikTokAccountSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    connected_by_name = serializers.CharField(
        source="connected_by.name", read_only=True, default=""
    )

    class Meta:
        model = TikTokAccount
        fields = [
            "id",
            "client",
            "client_name",
            "connected_by",
            "connected_by_name",
            "open_id",
            "union_id",
            "display_name",
            "username",
            "avatar_url",
            "access_token_expires_at",
            "refresh_token_expires_at",
            "scopes",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ClientSocialAccountSerializer(serializers.ModelSerializer):
    """Read view of a client→(provider account) link."""

    meta_page = MetaPageSerializer(read_only=True)
    tiktok_account = TikTokAccountSerializer(read_only=True)

    class Meta:
        model = ClientSocialAccount
        fields = [
            "id",
            "client",
            "provider",
            "meta_page",
            "tiktok_account",
            "is_default",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ClientSocialAccountSelectSerializer(serializers.Serializer):
    """Body for the `select_page` / `select_tiktok` actions.

    Pick which authorized page/account should be the default link for
    publishing under (client, provider).
    """

    client_id = serializers.IntegerField()
    provider = serializers.ChoiceField(choices=SocialProviderChoices.choices)
    meta_page_id = serializers.IntegerField(required=False)
    tiktok_account_id = serializers.IntegerField(required=False)

    def validate(self, attrs):
        provider = attrs["provider"]
        if provider in (
            SocialProviderChoices.FACEBOOK,
            SocialProviderChoices.INSTAGRAM,
        ):
            if not attrs.get("meta_page_id"):
                raise serializers.ValidationError(
                    "meta_page_id is required for facebook/instagram."
                )
        elif provider == SocialProviderChoices.TIKTOK:
            if not attrs.get("tiktok_account_id"):
                raise serializers.ValidationError(
                    "tiktok_account_id is required for tiktok."
                )
        return attrs


class ConnectUrlResponseSerializer(serializers.Serializer):
    """Response shape for the connect endpoint."""

    authorization_url = serializers.URLField()
    provider = serializers.CharField()
    client_id = serializers.IntegerField()
    expires_in = serializers.IntegerField(help_text="State token lifetime in seconds.")
