from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.utils.html import format_html

from billing.models import Bill, BillVendorInvoice, PayableBill
from library.models import Asset
from library.constants import AssetTypeChoices


class AssetInline(GenericTabularInline):
    model = Asset
    ct_field = "content_type"
    ct_fk_field = "object_id"

    extra = 0
    can_delete = False
    show_change_link = True

    readonly_fields = (
        "file_link",
        "asset_type",
        "file_type",
        "tags",
        "details",
        "created_at",
    )

    fields = (
        "file_link",
        "asset_type",
        "file_type",
        "tags",
        "details",
        "created_at",
    )

    def file_link(self, obj):
        if obj.file:
            return format_html(
                '<a href="{}" target="_blank">Download</a>', obj.file.url
            )
        return "-"

    file_link.short_description = "File"


class BillVendorInvoiceInline(admin.TabularInline):
    model = BillVendorInvoice
    extra = 0
    autocomplete_fields = ("asset",)
    can_delete = False

    readonly_fields = (
        "asset_file",
        "asset_type",
        "file_type",
        "tags",
        "created_at",
    )

    fields = (
        "asset",
        "asset_file",
        "asset_type",
        "file_type",
        "tags",
        "created_at",
    )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "asset":
            kwargs["queryset"] = Asset.objects.filter(
                asset_type=AssetTypeChoices.BILL_INVOICE
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def asset_file(self, obj):
        if obj.asset and obj.asset.file:
            return format_html(
                '<a href="{}" target="_blank">Download</a>', obj.asset.file.url
            )
        return "-"

    def asset_type(self, obj):
        return obj.asset.asset_type if obj.asset else "-"

    def file_type(self, obj):
        return obj.asset.file_type if obj.asset else "-"

    def tags(self, obj):
        return ", ".join(obj.asset.tags or []) if obj.asset else "-"

    asset_file.short_description = "File"
    asset_type.short_description = "Asset Type"
    file_type.short_description = "File Type"
    tags.short_description = "Tags"


@admin.register(Bill)
class BillAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "client",
        "project",
        "order",
        "purchase_orders_display",
        "total_amount",
        "status",
        "bill_date",
        "due_date",
        "is_mailed",
    )

    def purchase_orders_display(self, obj):
        """Display purchase order codes as comma-separated list."""
        po_codes = obj.purchase_orders.values_list("code", flat=True)
        return ", ".join(str(code) for code in po_codes) if po_codes else "-"

    purchase_orders_display.short_description = "Purchase Orders"

    filter_horizontal = ("purchase_orders",)

    list_filter = (
        "status",
        "is_mailed",
        "bill_date",
        "due_date",
    )

    search_fields = (
        "code",
        "client__name",
        "client__email",
        "notes",
    )

    readonly_fields = (
        "code",
        "subtotal",
        "tax_total",
        "discount_total",
        "total_amount",
        "bill_date",
        "draft_at",
        "approved_at",
        "sent_at",
        "paid_at",
        "cancelled_at",
        "mailed_at",
        "created_at",
        "updated_at",
        "deposited_at",
    )

    fieldsets = (
        (
            "Reference Information",
            {
                "fields": (
                    "client",
                    "project",
                    "order",
                    "purchase_orders",
                    "code",
                )
            },
        ),
        ("Line Items", {"fields": ("line_items",)}),
        (
            "Financial Details",
            {
                "fields": (
                    "subtotal",
                    "discount_type",
                    "discount_value",
                    "discount_total",
                    "tax_type",
                    "tax_value",
                    "tax_total",
                    "total_amount",
                )
            },
        ),
        (
            "Dates",
            {
                "fields": (
                    "bill_date",
                    "due_date",
                )
            },
        ),
        (
            "Status & Tracking",
            {
                "fields": (
                    "status",
                    "is_mailed",
                    "mailed_at",
                    "draft_at",
                    "approved_at",
                    "sent_at",
                    "paid_at",
                    "cancelled_at",
                    "deposited_at",
                )
            },
        ),
        ("Additional Information", {"fields": ("notes",)}),
    )

    inlines = (
        AssetInline,  # Bill PDFs
        BillVendorInvoiceInline,  # Vendor invoices
    )


@admin.register(PayableBill)
class PayableBillAdmin(admin.ModelAdmin):
    pass
