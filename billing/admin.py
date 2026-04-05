from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.utils.html import format_html

from billing.models import (
    Bill,
    BillVendorInvoice,
    Invoice,
    InvoiceAdditionalFeeLine,
    InvoiceAsset,
    InvoiceProductLineItem,
    InvoiceTaskLine,
    InvoiceVendorServiceLine,
    PayableBill,
    ProjectTimeTrackerLine,
    InvoicePOLine,
)
from library.models import Asset
from library.constants import AssetTypeChoices


class InvoicePOLineItemInline(admin.TabularInline):
    model = InvoicePOLine
    extra = 0


class InvoiceProductLineItemInline(admin.TabularInline):
    model = InvoiceProductLineItem
    extra = 0
    autocomplete_fields = ["product", "parent", "ref_co_item"]


class InvoiceVendorServiceLineItemInline(admin.TabularInline):
    model = InvoiceVendorServiceLine
    extra = 0


class InvoiceAdditionalFeeLineItemInline(admin.TabularInline):
    model = InvoiceAdditionalFeeLine
    extra = 0


class ProjectTimeTrackerLineItemInline(admin.TabularInline):
    model = ProjectTimeTrackerLine
    extra = 0


class InvoiceTaskLineItemInline(admin.TabularInline):
    model = InvoiceTaskLine
    extra = 0
    autocomplete_fields = ["task"]

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "task":
            kwargs["queryset"] = db_field.remote_field.model.objects.filter(
                is_billable=True
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class InvoiceAssetInline(admin.TabularInline):
    model = InvoiceAsset
    extra = 0


@admin.register(PayableBill)
class PayableBillAdmin(admin.ModelAdmin):
    pass


@admin.register(InvoiceProductLineItem)
class InvoiceProductLineItemAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "invoice",
        "product",
        "quantity",
        "unit_price",
        "amount",
        "is_taxable",
    )
    list_filter = ("is_taxable",)
    search_fields = ("invoice__code", "product__name", "product__sku", "product__id")
    list_select_related = ("invoice", "product", "parent", "ref_co_item")
    autocomplete_fields = ("invoice", "product", "parent", "ref_co_item")


@admin.register(InvoiceTaskLine)
class InvoiceTaskLineAdmin(admin.ModelAdmin):
    list_display = ("id", "invoice", "task", "is_taxable")
    list_filter = ("is_taxable",)
    search_fields = ("invoice__code", "task__name", "task__id", "task__project__name")
    list_select_related = ("invoice", "task", "task__project")
    autocomplete_fields = ("invoice", "task")


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    search_fields = ("=id", "code")
    inlines = [
        # InvoiceProductLineItemInline,
        # InvoiceVendorServiceLineItemInline,
        InvoiceAdditionalFeeLineItemInline,
        # ProjectTimeTrackerLineItemInline,
        InvoiceTaskLineItemInline,
        # InvoiceAssetInline,
        InvoicePOLineItemInline,
    ]
