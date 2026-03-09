from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.utils.html import format_html

from billing.models import (
    Bill,
    BillVendorInvoice,
    Invoice,
    InvoiceAsset,
    InvoiceTaskLine,
    PayableBill,
)
from library.models import Asset
from library.constants import AssetTypeChoices


class InvoiceTaskLineItemInline(admin.TabularInline):
    model = InvoiceTaskLine
    extra = 0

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


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    inlines = [InvoiceTaskLineItemInline, InvoiceAssetInline]
