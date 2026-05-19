"""
apps/social/serializers.py

DRF serializers for all S-workstream entities.
"""
from rest_framework import serializers

from .models import (
    Concept, ConceptBatch, Shoot, ShootChecklistItem, ContentItem,
    DateChangeRequest, PerformanceMetric, PerformanceReport,
    StaticDesignBrief, ClientFeed,
)

CONCEPT_STATUS_AT_FIELDS = [
    'raw_idea_at', 'scoped_at', 'preview_ready_at', 'sent_at',
    'selected_at', 'rejected_at', 'deferred_at', 'archived_at',
    'captured_at', 'deployed_at',
]
BATCH_STATUS_AT_FIELDS = [
    'drafting_at', 'sent_at', 'client_reviewing_at',
    'finalized_at', 'revision_requested_at',
]
SHOOT_STATUS_AT_FIELDS = [
    'scheduled_at', 'in_prep_at', 'ready_at', 'captured_at',
    'assets_uploaded_at', 'complete_at', 'cancelled_at',
]
CHECKLIST_STATUS_AT_FIELDS = ['pending_at', 'completed_at', 'skipped_at']
CONTENT_STATUS_AT_FIELDS = [
    'draft_at', 'scheduled_status_at', 'in_production_at',
    'ready_to_deploy_at', 'pending_client_review_at', 'deployed_at',
]
REQUEST_STATUS_AT_FIELDS = ['pending_at', 'approved_at', 'declined_at']
BRIEF_STATUS_AT_FIELDS = ['queued_at', 'in_progress_at', 'review_at', 'delivered_at']


class ConceptSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True)
    proposed_by_name = serializers.CharField(source='proposed_by.get_full_name', read_only=True)
    
    class Meta:
        model = Concept
        fields = [
            'id', 'client', 'client_name', 'title', 'description', 'direction',
            'format', 'platforms', 'themes', 'status', 'batch',
            'proposed_by', 'proposed_by_name',
            'preview_asset_url', 'final_asset_url',
            'client_comment',
            *CONCEPT_STATUS_AT_FIELDS,
            'created_at', 'updated_at',
        ]
        read_only_fields = [*CONCEPT_STATUS_AT_FIELDS, 'created_at', 'updated_at']


class ConceptBatchSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True)
    concepts = ConceptSerializer(many=True, read_only=True)
    
    class Meta:
        model = ConceptBatch
        fields = [
            'id', 'client', 'client_name', 'week_of', 'status',
            'deadline', *BATCH_STATUS_AT_FIELDS,
            'concepts', 'created_at',
        ]
        read_only_fields = [*BATCH_STATUS_AT_FIELDS, 'created_at']


class ShootChecklistItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShootChecklistItem
        fields = [
            'id', 'sort_order', 'item_type', 'title', 'description',
            'status', 'deadline', 'docusign_envelope_id',
            *CHECKLIST_STATUS_AT_FIELDS,
        ]
        read_only_fields = CHECKLIST_STATUS_AT_FIELDS


class ShootSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True)
    checklist_items = ShootChecklistItemSerializer(many=True, read_only=True)
    concepts_count = serializers.IntegerField(source='concepts.count', read_only=True)
    crew_summary = serializers.SerializerMethodField()
    prep_progress = serializers.SerializerMethodField()
    
    class Meta:
        model = Shoot
        fields = [
            'id', 'client', 'client_name', 'date', 'start_time', 'end_time',
            'location', 'location_address', 'status',
            *SHOOT_STATUS_AT_FIELDS,
            'concepts_count', 'crew_summary', 'checklist_items',
            'prep_progress',
            'created_at', 'updated_at',
        ]
        read_only_fields = [*SHOOT_STATUS_AT_FIELDS, 'created_at', 'updated_at']
    
    def get_crew_summary(self, obj):
        return [
            {'user_id': sc.member.id, 'name': sc.member.get_full_name(), 'role': sc.role_label}
            for sc in obj.shootcrew_set.all()
        ]
    
    def get_prep_progress(self, obj):
        total = obj.checklist_items.count()
        complete = obj.checklist_items.filter(status='complete').count()
        return {'complete': complete, 'total': total}


class ContentItemSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True)
    owner_name = serializers.CharField(source='owner.get_full_name', read_only=True)
    concept_title = serializers.CharField(source='concept.title', read_only=True)
    
    class Meta:
        model = ContentItem
        fields = [
            'id', 'client', 'client_name', 'concept', 'concept_title',
            'title', 'platform', 'scheduled_at', 'owner', 'owner_name',
            'status', *CONTENT_STATUS_AT_FIELDS,
            'deployed_asset_url', 'deployed_platform_id',
            'deliverable_asset_url',
            'created_at', 'updated_at',
        ]
        read_only_fields = [
            *CONTENT_STATUS_AT_FIELDS,
            'deployed_asset_url', 'deployed_platform_id',
            'created_at', 'updated_at',
        ]


class DateChangeRequestSerializer(serializers.ModelSerializer):
    content_item_title = serializers.CharField(source='content_item.title', read_only=True)
    client_name = serializers.CharField(source='content_item.client.name', read_only=True)
    
    class Meta:
        model = DateChangeRequest
        fields = [
            'id', 'content_item', 'content_item_title', 'client_name',
            'requested_by', 'requested_by_name',
            'current_date', 'requested_date', 'reason',
            'status', *REQUEST_STATUS_AT_FIELDS, 'decision_comment',
            'created_at',
        ]
        read_only_fields = [*REQUEST_STATUS_AT_FIELDS, 'created_at']


class PerformanceMetricSerializer(serializers.ModelSerializer):
    class Meta:
        model = PerformanceMetric
        fields = [
            'id', 'content_item', 'captured_at',
            'reach', 'impressions', 'engagement_count', 'engagement_rate',
            'saves', 'shares', 'comments',
        ]


class PerformanceReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = PerformanceReport
        fields = [
            'id', 'client', 'period_start', 'period_end', 'period_type',
            'narrative', 'strategic_insights', 'generated_at',
        ]


class StaticDesignBriefSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source='client.name', read_only=True)
    assigned_to_name = serializers.CharField(source='assigned_to.get_full_name', read_only=True)
    requester_name = serializers.CharField(source='requester.get_full_name', read_only=True)
    parent_concept_title = serializers.CharField(source='parent_concept.title', read_only=True)
    brand_kit = serializers.SerializerMethodField()
    
    class Meta:
        model = StaticDesignBrief
        fields = [
            'id', 'parent_concept', 'parent_concept_title',
            'client', 'client_name',
            'title', 'deliverable_spec', 'direction',
            'due_date', 'deploy_date',
            'assigned_to', 'assigned_to_name',
            'requester', 'requester_name',
            'status', *BRIEF_STATUS_AT_FIELDS,
            'final_asset_url', 'revision_history',
            'brand_kit',
            'created_at', 'updated_at',
        ]
        read_only_fields = [*BRIEF_STATUS_AT_FIELDS, 'created_at', 'updated_at']
    
    def get_brand_kit(self, obj):
        return getattr(obj.client, 'brand_kit', {})


class ClientFeedSerializer(serializers.ModelSerializer):
    class Meta:
        model = ClientFeed
        fields = [
            'id', 'event_type', 'title', 'body',
            'related_object_id', 'related_object_type',
            'is_read', 'created_at',
        ]


# === Portal-specific serializers (subset/safe versions) ===

class PortalConceptSerializer(serializers.ModelSerializer):
    """Concept fields safe for client portal exposure."""
    
    class Meta:
        model = Concept
        fields = [
            'id', 'title', 'description', 'format', 'platforms',
            'preview_asset_url', 'status',
            'sent_at', 'selected_at', 'rejected_at', 'deferred_at',
        ]
        read_only_fields = ['sent_at', 'selected_at', 'rejected_at', 'deferred_at']


class PortalContentItemSerializer(serializers.ModelSerializer):
    """ContentItem fields safe for client portal exposure."""
    
    class Meta:
        model = ContentItem
        fields = [
            'id', 'title', 'platform', 'scheduled_at', 'status',
            'deployed_at', 'deployed_asset_url',
        ]
        read_only_fields = ['deployed_at', 'deployed_asset_url']


class DateChangeRequestCreateSerializer(serializers.Serializer):
    """For client-side date change submissions."""
    content_item_id = serializers.IntegerField()
    requested_date = serializers.DateField()
    reason = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    requested_by_name = serializers.CharField(max_length=200)
