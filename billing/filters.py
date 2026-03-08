"""
Filters for billing app.
"""

import django_filters
from app.utils.filters import BaseModelFilterSet
from billing.models import Bill, InvoiceAsset, PayableBill


class InvoiceFilterSet(django_filters.FilterSet):
    """FilterSet for Bill model with query parameters."""

    client = django_filters.NumberFilter(
        field_name="client", help_text="Filter by client ID"
    )
    project = django_filters.NumberFilter(
        field_name="project", help_text="Filter by project ID"
    )
    order = django_filters.NumberFilter(
        field_name="order", help_text="Filter by sales order ID"
    )
    purchase_order = django_filters.NumberFilter(
        field_name="purchase_order", help_text="Filter by purchase order ID"
    )
    status = django_filters.CharFilter(
        field_name="status",
        help_text="Filter by bill status (draft, approved, sent, paid, cancelled, overdue)",
    )
    is_mailed = django_filters.BooleanFilter(
        field_name="is_mailed", help_text="Filter by email status (true/false)"
    )

    class Meta:
        model = Bill
        fields = ["client", "project", "order", "purchase_order", "status", "is_mailed"]


class PayableBillFilterSet(django_filters.FilterSet):
    class Meta:
        model = PayableBill
        fields = ["status"]


class InvoiceAssetFilterSet(BaseModelFilterSet):
    class Meta:
        model = InvoiceAsset
        fields = ["invoice", "is_email_attachment"]
