"""
apps/social/admin.py

Django admin registration for all S-workstream models.
"""
from django.contrib import admin

from .models import (
    Concept, ConceptBatch, Shoot, ShootCrew, ShootChecklistItem,
    ContentItem, DateChangeRequest, PerformanceMetric,
    PerformanceReport, StaticDesignBrief, ClientFeed,
)


class ShootCrewInline(admin.TabularInline):
    model = ShootCrew
    extra = 0


class ShootChecklistItemInline(admin.TabularInline):
    model = ShootChecklistItem
    extra = 0
    fields = ['ordering', 'item_type', 'title', 'status', 'deadline']


@admin.register(Concept)
class ConceptAdmin(admin.ModelAdmin):
    list_display = ['title', 'client', 'status', 'format', 'batch', 'proposed_by']
    list_filter = ['status', 'format', 'client']
    search_fields = ['title', 'description', 'themes']
    raw_id_fields = ['batch', 'proposed_by']


@admin.register(ConceptBatch)
class ConceptBatchAdmin(admin.ModelAdmin):
    list_display = ['client', 'week_of', 'status', 'sent_at', 'finalized_at', 'deadline']
    list_filter = ['status', 'client']


@admin.register(Shoot)
class ShootAdmin(admin.ModelAdmin):
    list_display = ['client', 'date', 'location', 'status']
    list_filter = ['status', 'client', 'date']
    inlines = [ShootCrewInline, ShootChecklistItemInline]


@admin.register(ShootChecklistItem)
class ShootChecklistItemAdmin(admin.ModelAdmin):
    list_display = ['shoot', 'title', 'item_type', 'status', 'deadline']
    list_filter = ['status', 'item_type']


@admin.register(ContentItem)
class ContentItemAdmin(admin.ModelAdmin):
    list_display = ['title', 'client', 'platform', 'scheduled_at', 'status', 'owner']
    list_filter = ['status', 'platform', 'client']
    search_fields = ['title']
    raw_id_fields = ['concept', 'owner']


@admin.register(DateChangeRequest)
class DateChangeRequestAdmin(admin.ModelAdmin):
    list_display = ['content_item', 'current_date', 'requested_date', 'status']
    list_filter = ['status']


@admin.register(PerformanceMetric)
class PerformanceMetricAdmin(admin.ModelAdmin):
    list_display = ['content_item', 'captured_at', 'reach', 'engagement_rate']
    list_filter = ['captured_at']
    raw_id_fields = ['content_item']


@admin.register(PerformanceReport)
class PerformanceReportAdmin(admin.ModelAdmin):
    list_display = ['client', 'period_type', 'period_start', 'period_end', 'generated_at']
    list_filter = ['period_type', 'client']


@admin.register(StaticDesignBrief)
class StaticDesignBriefAdmin(admin.ModelAdmin):
    list_display = ['title', 'client', 'status', 'due_date', 'assigned_to', 'requester']
    list_filter = ['status', 'client']
    raw_id_fields = ['parent_concept', 'assigned_to', 'requester']


@admin.register(ClientFeed)
class ClientFeedAdmin(admin.ModelAdmin):
    list_display = ['client', 'event_type', 'title', 'created_at', 'is_read']
    list_filter = ['event_type', 'is_read', 'client']
    search_fields = ['title', 'body']
    raw_id_fields = ['client', 'content_type']
