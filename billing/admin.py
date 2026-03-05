from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.utils.html import format_html

from billing.models import (
    Bill,
    BillVendorInvoice,
    Invoice,
    InvoiceTaskLine,
    PayableBill,
)
from library.models import Asset
from library.constants import AssetTypeChoices


class InvoiceTaskLineItemInline(admin.TabularInline):
    model = InvoiceTaskLine
    extra = 0


@admin.register(PayableBill)
class PayableBillAdmin(admin.ModelAdmin):
    pass


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    inlines = [InvoiceTaskLineItemInline]
