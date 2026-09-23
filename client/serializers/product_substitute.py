from __future__ import annotations

from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.models import ProductSubstitute
from inventory.models import Product
from inventory.serializers import ProductBasicInfoSerializer


class ProductSubstituteSerializer(BaseModelSerializer):
    """One link in a product's ordered substitute chain.

    ``ordering`` is the preference rank: the lowest active row whose substitute
    has stock is the one to fall back to.
    """

    representor_serializers = {
        "product": ProductBasicInfoSerializer,
        "substitute": ProductBasicInfoSerializer,
    }

    class Meta:
        model = ProductSubstitute
        fields = [
            "id",
            "product",
            "substitute",
            "ordering",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def _field_value(self, attrs: dict, field: str):
        if field in attrs:
            return attrs[field]
        return getattr(self.instance, field, None)

    def validate(self, attrs):
        product: Product | None = self._field_value(attrs, "product")
        substitute: Product | None = self._field_value(attrs, "substitute")

        if product and substitute:
            if product.pk == substitute.pk:
                raise serializers.ValidationError(
                    {"substitute": "A product cannot substitute itself."}
                )
            # The list is scoped by the original product's client, so a
            # substitute from another tenant would leak that product's details.
            same_client = (
                product.client_id
                and substitute.client_id
                and product.client_id == substitute.client_id
            )
            same_company = (
                product.company_id
                and substitute.company_id
                and product.company_id == substitute.company_id
            )
            if not (same_client or same_company):
                raise serializers.ValidationError(
                    {
                        "substitute": (
                            "Substitute must belong to the same client or company "
                            "as the product it replaces."
                        )
                    }
                )
        return attrs
