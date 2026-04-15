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


class QuoteServiceLineInline(admin.TabularInline):
    model = QuoteServiceLine
    extra = 0
    readonly_fields = ["client_rate", "line_total"]


@admin.register(Quote)
class QuoteAdmin(admin.ModelAdmin):
    list_display = ["code", "client", "title", "status", "total", "quote_date", "expiry_date"]
    list_filter = ["status", "quote_date"]
    search_fields = ["code", "title", "client__name"]
    inlines = [QuoteLineItemInline, QuoteServiceLineInline]
    readonly_fields = ["code", "subtotal", "tax_amount", "total"]


@admin.register(PricingRule)
class PricingRuleAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "markup_method", "markup_value", "use_baseline_cost", "is_active"]
    list_filter = ["is_active", "markup_method"]


@admin.register(ShippingMarkupRule)
class ShippingMarkupRuleAdmin(admin.ModelAdmin):
    list_display = ["name", "percentage_markup", "flat_fee", "is_active"]
