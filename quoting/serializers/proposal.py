from rest_framework import serializers
from user.models import User
from project.models.catalog import MerchItem
from quoting.models import (
    Proposal,
    ProposalInterview,
    ProposalStatusChoices,
    ProposalTemplate,
    Quote,
)

from .quote import UserMiniSerializer


class MerchItemMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = MerchItem
        fields = ["id", "name"]


class ProposalTemplateSerializer(serializers.ModelSerializer):
    merch_items = MerchItemMiniSerializer(many=True, read_only=True)
    merch_item_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=MerchItem.objects.all(),
        source="merch_items",
        write_only=True,
        required=False,
    )
    created_by = UserMiniSerializer(read_only=True)
    thumbnail_url = serializers.SerializerMethodField()

    class Meta:
        model = ProposalTemplate
        fields = [
            "id",
            "name",
            "description",
            "template_type",
            "merch_items",
            "merch_item_ids",
            "thumbnail",
            "thumbnail_url",
            "html_design",
            "json_design",
            "created_by",
            "created_at",
        ]
        read_only_fields = ["id", "created_by", "created_at"]

    def validate(self, attrs):
        # merch_items only required for merchandise/mixed templates
        template_type = attrs.get(
            "template_type",
            self.instance.template_type if self.instance else "merchandise",
        )
        merch_items = attrs.get("merch_items")
        if template_type in ("merchandise", "mixed") and merch_items is not None and not merch_items:
            raise serializers.ValidationError(
                {"merch_item_ids": "Merchandise templates require at least one merch item."}
            )
        return attrs

    def get_thumbnail_url(self, obj):
        if not obj.thumbnail:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.thumbnail.url)
        return obj.thumbnail.url


class ProposalTemplateListSerializer(serializers.ModelSerializer):
    merch_items = MerchItemMiniSerializer(many=True, read_only=True)
    created_by_name = serializers.CharField(source="created_by.name", read_only=True)
    thumbnail_url = serializers.SerializerMethodField()

    class Meta:
        model = ProposalTemplate
        fields = [
            "id",
            "name",
            "description",
            "template_type",
            "merch_items",
            "thumbnail_url",
            "created_by",
            "created_by_name",
            "created_at",
        ]

    def get_thumbnail_url(self, obj):
        if not obj.thumbnail:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.thumbnail.url)
        return obj.thumbnail.url


class ProposalSerializer(serializers.ModelSerializer):
    quote = serializers.PrimaryKeyRelatedField(
        queryset=Quote.objects.all(),
        required=False,
        allow_null=True,
    )
    quote_code = serializers.SerializerMethodField()
    client = UserMiniSerializer(read_only=True)
    client_id = serializers.PrimaryKeyRelatedField(
        source="client",
        queryset=User.objects.filter(role="client"),
        write_only=True,
        required=False,
        allow_null=True,
    )
    password = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        trim_whitespace=False,
    )

    class Meta:
        model = Proposal
        fields = [
            "id",
            "code",
            "public_token",
            "quote",
            "quote_code",
            "client",
            "client_id",
            "title",
            "client_email",
            "html_design",
            "json_design",
            "status",
            "revision_comment",
            "approved_at",
            "rejected_at",
            "sent_at",
            "failed_at",
            "revision_at",
            "expired_at",
            "converted_at",
            "send_error",
            "approved_line_item_ids",
            "approved_service_line_ids",
            "expiry_date",
            "is_password_protected",
            "password",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "code",
            "public_token",
            "status",
            "revision_comment",
            "approved_at",
            "rejected_at",
            "sent_at",
            "failed_at",
            "revision_at",
            "expired_at",
            "converted_at",
            "send_error",
            "approved_line_item_ids",
            "approved_service_line_ids",
            "created_at",
            "updated_at",
        ]

    def get_quote_code(self, obj):
        if obj.quote_id is None:
            return None
        return obj.quote.code

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None:
            editable_statuses = (
                ProposalStatusChoices.DRAFT,
                ProposalStatusChoices.FAILED,
            )
            if (
                self.instance.status not in editable_statuses
                or self.instance.quote_id is not None
            ):
                self.fields["quote"].read_only = True

    def validate(self, attrs):
        quote = attrs.get("quote")
        if quote is None and self.instance is not None:
            quote = self.instance.quote
        if self.instance is None and quote and Proposal.objects.filter(quote=quote).exists():
            raise serializers.ValidationError(
                {"quote": "This quote already has a proposal."}
            )
        editable_statuses = (
            ProposalStatusChoices.DRAFT,
            ProposalStatusChoices.FAILED,
        )
        if self.instance and self.instance.status not in editable_statuses:
            errors = {}
            if (
                "html_design" in attrs
                and attrs["html_design"] != self.instance.html_design
            ):
                errors["html_design"] = (
                    "Proposal HTML cannot be changed after it has been sent."
                )
            if (
                "json_design" in attrs
                and attrs.get("json_design") != self.instance.json_design
            ):
                errors["json_design"] = (
                    "Proposal design cannot be changed after it has been sent."
                )
            if errors:
                raise serializers.ValidationError(errors)
        return attrs

    def _configure_password(self, proposal: Proposal, validated_data: dict) -> str | None:
        password_provided = "password" in validated_data
        password = validated_data.pop("password", None) if password_provided else None
        is_protected = validated_data.get(
            "is_password_protected",
            proposal.is_password_protected,
        )
        proposal.is_password_protected = is_protected

        if not is_protected:
            proposal.password_encrypted = ""
            return None

        if password_provided and password:
            proposal.set_proposal_password(password)
            return None

        if proposal.password_encrypted:
            return None

        generated = proposal.generate_password()
        proposal.set_proposal_password(generated)
        return generated

    def create(self, validated_data):
        proposal = Proposal()
        generated = self._configure_password(proposal, validated_data)
        for attr, value in validated_data.items():
            setattr(proposal, attr, value)
        proposal.save()
        if generated:
            proposal._generated_password = generated
        return proposal

    def update(self, instance, validated_data):
        generated = self._configure_password(instance, validated_data)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if generated:
            instance._generated_password = generated
        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        generated = getattr(instance, "_generated_password", None)
        if generated:
            data["password"] = generated
        return data


class ProposalPasswordVerifySerializer(serializers.Serializer):
    password = serializers.CharField(trim_whitespace=False)


class ProposalListSerializer(serializers.ModelSerializer):
    quote_code = serializers.SerializerMethodField()

    class Meta:
        model = Proposal
        fields = [
            "id",
            "code",
            "quote",
            "quote_code",
            "client",
            "title",
            "client_email",
            "status",
            "is_password_protected",
            "sent_at",
            "failed_at",
            "send_error",
            "approved_at",
            "rejected_at",
            "revision_at",
            "expired_at",
            "converted_at",
            "expiry_date",
            "created_at",
        ]

    def get_quote_code(self, obj):
        if obj.quote_id is None:
            return None
        return obj.quote.code


class ProposalRevisionSerializer(serializers.Serializer):
    comment = serializers.CharField(allow_blank=False, trim_whitespace=True)


class ProposalPartialApprovalSerializer(serializers.Serializer):
    approved_line_item_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )
    approved_service_line_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )


# ---------------------------------------------------------------------------
# Proposal Interview
# ---------------------------------------------------------------------------


class ProposalInterviewDetailSerializer(serializers.ModelSerializer):
    """Read interview answers + AI-generated sections."""

    client_name = serializers.SerializerMethodField()
    client_email = serializers.SerializerMethodField()
    source = serializers.CharField(read_only=True)
    sections = serializers.SerializerMethodField()

    class Meta:
        model = ProposalInterview
        fields = [
            "id",
            "title",
            "primary_type",
            "source",
            "quote_id",
            "proposal_id",
            "client_id",
            "client_name",
            "client_email",
            "answers",
            "generated_sections",
            "sections",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "title",
            "primary_type",
            "source",
            "quote_id",
            "proposal_id",
            "client_id",
            "client_name",
            "client_email",
            "answers",
            "generated_sections",
            "sections",
            "created_at",
            "updated_at",
        ]

    def get_client_name(self, obj):
        return obj.client.name if obj.client else ""

    def get_client_email(self, obj):
        return obj.client.email if obj.client else ""

    def get_sections(self, obj):
        from quoting.services.proposal_interview import to_sections_array

        return to_sections_array(obj.generated_sections)


class ProposalInterviewSubmitSerializer(serializers.Serializer):
    """
    One-shot submit: client/quote + all answers → GrapesJS proposal.
    Single form, no layers, no draft/resume.
    """

    quote_id = serializers.IntegerField(required=False, allow_null=True)
    client_id = serializers.IntegerField(required=False, allow_null=True)
    client_email = serializers.EmailField(required=False, allow_blank=True)
    client_name = serializers.CharField(required=False, allow_blank=True, max_length=255)
    title = serializers.CharField(required=False, allow_blank=True, max_length=500)
    answers = serializers.DictField(required=True)
    template_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, attrs):
        quote_id = attrs.get("quote_id")
        client_id = attrs.get("client_id")
        client_email = (attrs.get("client_email") or "").strip()

        if not quote_id and not client_id and not client_email:
            raise serializers.ValidationError(
                "Provide quote_id, client_id, or client_email."
            )
        return attrs


class ProposalInterviewExtractFromFirefliesSerializer(serializers.Serializer):
    """
    Extract partial proposal-interview answers from Fireflies meeting transcript(s).
    Read-only — does not create an interview or proposal.
    """

    meeting_db_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
        default=list,
    )
    fireflies_ids = serializers.ListField(
        child=serializers.CharField(max_length=100),
        required=False,
        allow_empty=True,
        default=list,
    )

    def validate(self, attrs):
        meeting_db_ids = attrs.get("meeting_db_ids") or []
        fireflies_ids = [fid.strip() for fid in (attrs.get("fireflies_ids") or []) if fid and str(fid).strip()]
        attrs["fireflies_ids"] = fireflies_ids
        if not meeting_db_ids and not fireflies_ids:
            raise serializers.ValidationError(
                "Provide meeting_db_ids and/or fireflies_ids."
            )
        return attrs


class ProposalFromFirefliesSerializer(serializers.Serializer):
    """
    Extract proposal interview answers from a FirefliesMeeting transcript/summary.
    Does not create quoting.Proposal or ProposalInterview.
    """

    meeting_db_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    fireflies_id = serializers.CharField(
        required=False, allow_blank=True, max_length=100, default=""
    )
    quote_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    client_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    client_email = serializers.EmailField(required=False, allow_blank=True)
    title = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")
    project_type = serializers.CharField(required=False, allow_blank=True, max_length=32, default="other")
    template_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)

    def validate(self, attrs):
        fireflies_id = (attrs.get("fireflies_id") or "").strip()
        attrs["fireflies_id"] = fireflies_id
        if not attrs.get("meeting_db_id") and not fireflies_id:
            raise serializers.ValidationError(
                "Provide meeting_db_id and/or fireflies_id."
            )
        quote_id = attrs.get("quote_id")
        client_id = attrs.get("client_id")
        client_email = (attrs.get("client_email") or "").strip()
        attrs["client_email"] = client_email
        if not quote_id and not client_id and not client_email:
            raise serializers.ValidationError(
                "Provide quote_id, client_id, or client_email."
            )
        return attrs


class ProposalFromMarkdownSerializer(serializers.Serializer):
    """
    Extract proposal interview answers from an uploaded .md transcript.
    Does not create quoting.Proposal or ProposalInterview.
    """

    file = serializers.FileField(required=True, help_text="Markdown transcript file (.md)")
    quote_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    client_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    client_email = serializers.EmailField(required=False, allow_blank=True)
    title = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")
    project_type = serializers.CharField(required=False, allow_blank=True, max_length=32, default="other")
    template_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)

    def validate_file(self, value):
        name = (getattr(value, "name", "") or "").lower()
        if not name.endswith(".md"):
            raise serializers.ValidationError(
                "File must be a Markdown file with .md extension"
            )
        max_size = 10 * 1024 * 1024  # 10MB — match Excel/CSV upload serializers
        if value.size > max_size:
            raise serializers.ValidationError(
                f"File size must not exceed {max_size / (1024 * 1024):.0f}MB"
            )
        return value

    def validate(self, attrs):
        quote_id = attrs.get("quote_id")
        client_id = attrs.get("client_id")
        client_email = (attrs.get("client_email") or "").strip()
        attrs["client_email"] = client_email
        if not quote_id and not client_id and not client_email:
            raise serializers.ValidationError(
                "Provide quote_id, client_id, or client_email."
            )
        return attrs


class ProposalFromTranscriptURLSerializer(serializers.Serializer):
    """
    Extract proposal interview answers from a Fireflies view/share URL.
    Does not create quoting.Proposal or ProposalInterview.
    """

    url = serializers.URLField(required=True, help_text="Fireflies transcript / view URL")

    def validate_url(self, value: str) -> str:
        from ai_agents.services.fireflies_context_attach import (
            FirefliesContextAttachService,
        )
        from urllib.parse import urlparse

        normalized = (value or "").strip()
        if not normalized.startswith(("http://", "https://")):
            raise serializers.ValidationError("URL must start with http or https.")
        host = (urlparse(normalized).hostname or "").lower()
        if not host.endswith("fireflies.ai"):
            raise serializers.ValidationError(
                "URL must be a Fireflies view/share link (fireflies.ai)."
            )
        fireflies_id = FirefliesContextAttachService.parse_fireflies_id_from_url(
            normalized
        )
        if not fireflies_id:
            raise serializers.ValidationError(
                "Could not parse a Fireflies meeting ID from this URL."
            )
        return normalized
