from typing import Any
from app.utils.serializers import BaseModelSerializer
from purchase_order.models import (
    Vendor,
    PricingGroup,
    VendorService,
    VendorServicePricing,
)


class PricingGroupSerializer(BaseModelSerializer):
    class Meta:
        model = PricingGroup
        fields = "__all__"


class NamedFieldErrorMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for name, field in self.fields.items():
            field.error_messages.update({
                "required": f"The {name} field is required.",
                "null": f"The {name} field may not be null.",
                "blank": f"The {name} field may not be blank.",
                "invalid": f"The {name} field is invalid.",
            })

class VendorSerializer(BaseModelSerializer):
    class Meta:
        model = Vendor
        fields = "__all__"

    def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)

            for name, field in self.fields.items():
                field.error_messages.update({
                    "required": f"The {name} field is required.",
                    "null": f"The {name} field may not be null.",
                    "blank": f"The {name} field may not be blank.",
                    "invalid": f"The {name} field is invalid.",
                })


class VendorMiniSerializer(BaseModelSerializer, NamedFieldErrorMixin):
    class Meta:
        model = Vendor
        fields = ["id", "name", "vendor_type"]


class VendorServicePricingSerializer(BaseModelSerializer):
    representor_serializers = {"group": PricingGroupSerializer}

    class Meta:
        model = VendorServicePricing
        exclude = ["service"]


class VendorServiceSerializer(BaseModelSerializer):
    pricing = VendorServicePricingSerializer(many=True, required=False)
    representor_serializers = {"vendor": VendorMiniSerializer}

    class Meta:
        model = VendorService
        fields = "__all__"

    def create(self, validated_data: dict[str, Any]) -> Any:
        pricing_data = validated_data.pop("pricing", [])
        to_create = []
        vendor_service = VendorService.objects.create(**validated_data)
        for pricing_item in pricing_data:
            to_create.append(
                VendorServicePricing(service=vendor_service, **pricing_item)
            )
        VendorServicePricing.objects.bulk_create(to_create)
        return vendor_service

    def update(self, instance: Any, validated_data: dict[str, Any]) -> Any:
        pricing_data = validated_data.pop("pricing", None)
        instance = super().update(instance, validated_data)

        if pricing_data is None:
            return instance

        existing_pricing = {item.id: item for item in instance.pricing.all()}
        pricing_fields = ("name", "min_qty", "max_qty", "price", "price_type", "group")
        to_update: list[VendorServicePricing] = []
        to_create: list[VendorServicePricing] = []
        processed_ids: set[int] = set()

        for pricing_item in pricing_data:
            pricing_id = pricing_item.get("id")
            if pricing_id and pricing_id in existing_pricing:
                pricing_obj = existing_pricing[pricing_id]
                for field in pricing_fields:
                    if field in pricing_item:
                        setattr(pricing_obj, field, pricing_item[field])
                to_update.append(pricing_obj)
                processed_ids.add(pricing_id)
                continue

            pricing_item = dict(pricing_item)
            pricing_item.pop("id", None)
            to_create.append(VendorServicePricing(service=instance, **pricing_item))

        if to_update:
            VendorServicePricing.objects.bulk_update(to_update, pricing_fields)

        if to_create:
            VendorServicePricing.objects.bulk_create(to_create)

        stale_ids = set(existing_pricing) - processed_ids
        if stale_ids:
            VendorServicePricing.objects.filter(id__in=stale_ids).delete()

        return instance


class MiniVendorServiceSerializer(BaseModelSerializer):
    representor_serializers = {"vendor": VendorMiniSerializer}

    class Meta:
        model = VendorService
        fields = "__all__"
