from django.contrib import admin
from quoting.models import (
    Quote,
    QuoteLineItem,
    QuoteServiceLine,
    PricingRule,
    ShippingMarkupRule,
    Proposal,
    ProposalInterview,
    ConversionInterview,
    ProposalTemplate,
)


class QuoteLineItemInline(admin.TabularInline):
    model = QuoteLineItem
    extra = 0
    readonly_fields = ["line_total"]
    raw_id_fields = ["product", "vendor", "pricing_rule"]


class QuoteServiceLineInline(admin.TabularInline):
    model = QuoteServiceLine
    extra = 0
    readonly_fields = ["client_rate", "line_total"]
    raw_id_fields = ["vendor_service"]


@admin.register(Quote)
class QuoteAdmin(admin.ModelAdmin):
    list_display = ["code", "client", "title", "status", "total", "quote_date", "expiry_date"]
    list_filter = ["status", "quote_date"]
    search_fields = ["code", "title", "client__name"]
    inlines = [QuoteLineItemInline, QuoteServiceLineInline]
    readonly_fields = [
        "code",
        "subtotal",
        "tax_amount",
        "total",
        "sent_at",
        "failed_at",
        "approved_at",
        "rejected_at",
        "converted_at",
    ]
    raw_id_fields = ["client", "project", "prepared_by", "converted_order", "parent_quote", "ship_to_address"]
    list_select_related = ["client", "project", "prepared_by"]


@admin.register(PricingRule)
class PricingRuleAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "margin_type", "margin_value", "use_baseline_cost", "is_active"]
    list_filter = ["is_active", "margin_type"]


@admin.register(ShippingMarkupRule)
class ShippingMarkupRuleAdmin(admin.ModelAdmin):
    list_display = ["name", "percentage_markup", "flat_fee", "is_active"]


@admin.register(ProposalTemplate)
class ProposalTemplateAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "name",
        "created_by",
        "created_at",
    ]
    list_filter = ["merch_items", "created_at"]
    search_fields = ["name", "description", "merch_items__name"]
    readonly_fields = ["created_at"]
    raw_id_fields = ["created_by"]
    filter_horizontal = ["merch_items"]
    list_select_related = ["created_by"]


@admin.register(ProposalInterview)
class ProposalInterviewAdmin(admin.ModelAdmin):
    list_display = ["id", "client", "quote", "proposal", "primary_type", "created_at"]
    list_filter = ["primary_type"]
    search_fields = ["client__name", "client__email", "title"]
    raw_id_fields = ["quote", "proposal", "client"]
    readonly_fields = ["primary_type", "generated_sections", "created_at", "updated_at"]


@admin.register(ConversionInterview)
class ConversionInterviewAdmin(admin.ModelAdmin):
    list_display = ["id", "proposal", "quote", "status", "completed_by", "completed_at"]
    list_filter = ["status"]
    raw_id_fields = ["proposal", "quote", "completed_by"]
    readonly_fields = [
        "questions_snapshot",
        "answers",
        "completed_at",
        "created_at",
        "updated_at",
    ]


@admin.register(Proposal)
class ProposalAdmin(admin.ModelAdmin):
    list_display = [
        "code",
        "title",
        "quote",
        "client",
        "client_email",
        "status",
        "expiry_date",
        "is_password_protected",
        "sent_at",
        "created_at",
    ]
    list_filter = ["status"]
    search_fields = ["code", "title", "client_email", "quote__code", "public_token"]
    readonly_fields = [
        "code",
        "public_token",
        "password_encrypted",
        "html_design",
        "json_design",
        "approved_at",
        "rejected_at",
        "sent_at",
        "failed_at",
        "revision_at",
        "expired_at",
        "converted_at",
        "created_at",
        "updated_at",
    ]
    raw_id_fields = ["quote", "client"]
    list_select_related = ["quote", "client"]
