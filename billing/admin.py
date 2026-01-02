from django.contrib import admin
from billing.models import Bill


@admin.register(Bill)
class BillAdmin(admin.ModelAdmin):
    list_display = [
        "code",
        "client",
        "project",
        "order",
        "purchase_order",
        "total_amount",
        "status",
        "bill_date",
        "due_date",
        "is_mailed",
    ]
    list_filter = ["status", "is_mailed", "bill_date", "due_date"]
    search_fields = ["code", "client__name", "client__email", "notes"]
    readonly_fields = [
        "code",
        "subtotal",
        "tax_amount",
        "total_amount",
        "bill_date",
        "draft_at",
        "approved_at",
        "sent_at",
        "paid_at",
        "cancelled_at",
        "overdue_at",
        "mailed_at",
        "created_at",
        "updated_at",
    ]
    fieldsets = (
        ("Reference Information", {
            "fields": ("client", "project", "order", "purchase_order", "code")
        }),
        ("Line Items", {
            "fields": ("line_items",)
        }),
        ("Financial Details", {
            "fields": (
                "subtotal",
                "tax_amount",
                "tax_rate",
                "tax_type",
                "total_amount",
            )
        }),
        ("Dates", {
            "fields": ("bill_date", "due_date")
        }),
        ("Status & Tracking", {
            "fields": (
                "status",
                "is_mailed",
                "mailed_at",
                "draft_at",
                "approved_at",
                "sent_at",
                "paid_at",
                "cancelled_at",
                "overdue_at",
            )
        }),
        ("Additional Information", {
            "fields": ("notes",)
        }),
    )
