from django.contrib import admin
from quoting.models import (
    Quote,
    QuoteLineItem,
    QuoteServiceLine,
    PricingRule,
    ShippingMarkupRule,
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
    readonly_fields = ["code", "subtotal", "tax_amount", "total"]
    raw_id_fields = ["client", "project", "prepared_by", "converted_order", "parent_quote", "ship_to_address"]
    list_select_related = ["client", "project", "prepared_by"]


@admin.register(PricingRule)
class PricingRuleAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "margin_type", "margin_value", "use_baseline_cost", "is_active"]
    list_filter = ["is_active", "margin_type"]


@admin.register(ShippingMarkupRule)
class ShippingMarkupRuleAdmin(admin.ModelAdmin):
    list_display = ["name", "percentage_markup", "flat_fee", "is_active"]