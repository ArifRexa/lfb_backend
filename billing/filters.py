"""
Filters for billing app.
"""

import django_filters
from app.utils.filters import BaseModelFilterSet
from billing.models import Bill, InvoiceAsset, PayableBill


class InvoiceFilterSet(django_filters.FilterSet):
    """FilterSet for Bill model with query parameters."""

    class Meta:
        model = Bill
        fields = ["client", "project", "order", "status", "is_mailed"]


class PayableBillFilterSet(django_filters.FilterSet):
    class Meta:
        model = PayableBill
        fields = ["status"]


class InvoiceAssetFilterSet(BaseModelFilterSet):
    class Meta:
        model = InvoiceAsset
        fields = ["invoice", "is_email_attachment"]
