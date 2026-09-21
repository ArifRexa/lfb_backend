"""B12 — Opportunity conversational intake API serializers."""

from rest_framework import serializers

from project.constants import OpportunityTypeChoices, UrgencyChoices


class OpportunityIntakeSerializer(serializers.Serializer):
    client_id = serializers.IntegerField()
    title = serializers.CharField(max_length=500)
    opportunity_type = serializers.CharField(required=False, default="other")
    scope_summary = serializers.CharField(required=False, allow_blank=True, default="")
    urgency = serializers.ChoiceField(
        choices=UrgencyChoices.choices,
        required=False,
        default=UrgencyChoices.NORMAL,
    )
    vertical = serializers.CharField(required=False, allow_blank=True, default="")
    source = serializers.CharField(required=False, allow_blank=True, default="")
    context_document = serializers.CharField(required=False, allow_blank=True, default="")
    intake_answers = serializers.JSONField(required=False, default=dict)
    estimated_budget = serializers.DecimalField(
        max_digits=12, decimal_places=3, required=False, allow_null=True
    )
    target_date = serializers.DateField(required=False, allow_null=True)
    estimated_project_hours = serializers.DecimalField(
        max_digits=8, decimal_places=2, required=False, allow_null=True
    )
    is_net_new = serializers.BooleanField(required=False, default=True)
    needs_proposal = serializers.BooleanField(required=False, default=True)
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    fireflies_meeting_id = serializers.IntegerField(required=False, allow_null=True)

    def validate_opportunity_type(self, value):
        raw = (value or "other").strip().lower()
        if raw in ("merch", "merchandise"):
            return OpportunityTypeChoices.MERCHANDISE
        valid = {c for c, _ in OpportunityTypeChoices.choices}
        if raw not in valid:
            raise serializers.ValidationError(f"Invalid opportunity_type: {value}")
        return raw


class OpportunityIntakeResponseSerializer(serializers.Serializer):
    success = serializers.BooleanField()
    opportunity_id = serializers.IntegerField(required=False)
    code = serializers.CharField(required=False)
    title = serializers.CharField(required=False)
    status = serializers.CharField(required=False)
    opportunity_type = serializers.CharField(required=False)
    client = serializers.DictField(required=False)
    assigned_pm = serializers.DictField(required=False, allow_null=True)
    message = serializers.CharField(required=False)
    error = serializers.CharField(required=False)
