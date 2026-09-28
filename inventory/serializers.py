from django.db.models import Sum
from django.db.transaction import atomic
from drf_spectacular.utils import OpenApiExample, extend_schema_serializer
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.models import Company
from inventory.constants import VariantTypeChoices
from inventory.integration.shopify.services import ShopifyInventoryService
from inventory.models import (
    FinishedProduct,
    FinishedProductService,
    InventoryLocation,
    InventoryReservation,
    Location,
    Product,
    ShopifyLocation,
)
from inventory.services.locations import set_on_hand
from purchase_order.models import VendorService
from purchase_order.serializers.vendor import VendorMiniSerializer
from user.constants import UserRoleChoices
from user.models import ClientUser


class ShopifyLocationSerializer(BaseModelSerializer):
    class Meta:
        model = ShopifyLocation
        fields = "__all__"


class ShopifyLocationSyncSerializer(serializers.Serializer):
    """Resolve which Shopify store to sync locations for.

    Client-side roles are pinned to their own company's store; staff may pass
    any ``store_code`` (falling back to their own if omitted).
    """

    CLIENT_ROLES = (
        UserRoleChoices.CLIENT,
        UserRoleChoices.COMPANY_ADMIN,
        UserRoleChoices.COMPANY_MANAGER,
    )

    shopify_store_code = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text="Shopify store code, e.g. 'lfb-scout'. Either company or shopify_store_code is required.",
    )
    company = serializers.PrimaryKeyRelatedField(
        queryset=Company.objects.all(),
        required=False,
        help_text="Company to sync locations for. Either company or shopify_store_code is required.",
    )

    def validate(self, attrs: dict) -> dict:
        request = self.context.get("request")
        user = getattr(request, "user", None)
        initial = self.initial_data if isinstance(self.initial_data, dict) else {}
        store_code = (
            attrs.get("shopify_store_code")
            or initial.get("store_code")
            or ""
        ).strip()
        company = attrs.get("company")

        if user and getattr(user, "role", None) in self.CLIENT_ROLES:
            company = getattr(user, "company", None)
            if company is None:
                raise serializers.ValidationError(
                    {"company": "Company is required for this role."}
                )
            attrs["company"] = company
            attrs["shopify_store_code"] = (company.shopify_store_code or "").strip()
            return attrs

        if not company and not store_code:
            raise serializers.ValidationError(
                {"company": "Either company or shopify_store_code is required."}
            )
        if store_code:
            attrs["shopify_store_code"] = store_code.lower()
        return attrs

    def sync(self, validated_data: dict) -> dict:
        if validated_data.get("company"):
            company = validated_data.get("company")
            shopify_store_code = company.shopify_store_code or ""
        else:
            shopify_store_code = validated_data.get("shopify_store_code") or ""
            try:
                company = ShopifyInventoryService._company_for_store_code(
                    shopify_store_code
                )
            except ValueError as exc:
                raise serializers.ValidationError(
                    {"shopify_store_code": str(exc)}
                ) from exc

        ShopifyInventoryService.pull_shopify_locations(shopify_store_code)

        return ShopifyLocationSerializer(
            ShopifyLocation.objects.filter(company=company, is_active=True), many=True
        ).data


class ClientProductNameSerializer(BaseModelSerializer):
    def to_representation(self, instance):
        """
        If the user is a client, company admin, or company manager,
        return the display name of the product.
        Otherwise, return the name of the product.
        """
        data = super().to_representation(instance)

        context = self.context
        request = context.get("request")
        user = request.user if hasattr(request, "user") else None

        if (
            user
            and user.is_authenticated
            and user.role
            in [
                UserRoleChoices.CLIENT,
                UserRoleChoices.COMPANY_ADMIN,
                UserRoleChoices.COMPANY_MANAGER,
            ]
        ):
            data["name"] = instance.display_name or instance.name
        return data


class InventoryClientSerializer(BaseModelSerializer):
    company_name = serializers.CharField(
        read_only=True, source="client_profile.company_name"
    )

    class Meta:
        model = ClientUser
        fields = [
            "id",
            "name",
            "image",
            "email",
            "company_name",
            "is_shopify_inventory",
            "shopify_store_code",
        ]


class ShopifyIntegrationLocationSerializer(serializers.Serializer):
    id = serializers.CharField(
        help_text='shopify inventory location id, e.g. "gid://shopify/Location/111206629698"'
    )
    quantity = serializers.IntegerField(help_text="new quantity on that location")


class LocationSerializer(BaseModelSerializer):
    class Meta:
        model = Location
        fields = "__all__"


class InventoryLocationSerializer(BaseModelSerializer):
    representor_serializers = {
        "location": LocationSerializer,
        "shopify_location": ShopifyLocationSerializer,
    }

    class Meta:
        model = InventoryLocation
        fields = "__all__"
        extra_kwargs = {"product": {"required": False}}
        # Derived from InventoryReservation rows; never written through the API.
        read_only_fields = ["quantity_reserved", "quantity_incoming"]


class MiniProductSerializer(ClientProductNameSerializer):
    inventory_locations = InventoryLocationSerializer(many=True, read_only=True)
    quantity = serializers.IntegerField(read_only=True)
    reserved_quantity = serializers.IntegerField(read_only=True)
    available_quantity = serializers.IntegerField(read_only=True)

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "display_name",
            "unit_price",
            "unit_cost",
            "sku",
            "quantity",
            "reserved_quantity",
            "available_quantity",
            "inventory_locations",
            "category",
            "unit_weight",
            "color",
            "image",
            "dynamic_cost",
            "case_info",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        depth = self.context.get("depth", 1)
        if depth > 3:
            data["parent"] = None
            return data
        if instance.parent:
            serializer = MiniProductSerializer(
                instance.parent,
                context={**self.context, "depth": depth + 1},
            )
            data["parent"] = serializer.to_representation(instance.parent)
        else:
            data["parent"] = None
        return data


class MiniProductSerializerNoInventoryLocation(BaseModelSerializer):
    # same as MiniProductSerializer but excluding inventory_locations
    quantity = serializers.IntegerField(read_only=True)
    reserved_quantity = serializers.IntegerField(read_only=True)
    available_quantity = serializers.IntegerField(read_only=True)

    representor_serializers = {
        "supplier": VendorMiniSerializer,
    }

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "display_name",
            "unit_price",
            "unit_cost",
            "sku",
            "category",
            "color",
            "dynamic_cost",
            "quantity",
            "reserved_quantity",
            "available_quantity",
            "image",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        depth = self.context.get("depth", 1)
        if depth > 3:
            data["parent"] = None
            return data
        if instance.parent:
            serializer = MiniProductSerializerNoInventoryLocation(
                instance.parent,
                context={**self.context, "depth": depth + 1},
            )
            data["parent"] = serializer.to_representation(instance.parent)
        else:
            data["parent"] = None
        return data


def apply_inventory_locations(
    product: Product,
    rows: list[dict] | None,
    *,
    create_default: bool = False,
) -> list[InventoryLocation]:
    """Set on-hand for nested location rows. Omitted existing rows are left alone."""
    applied: list[InventoryLocation] = []
    for row in rows or []:
        location = row.get("location")
        if location is None:
            continue
        extra = {}
        if "shopify_integration" in row:
            extra["shopify_integration"] = row.get("shopify_integration")
        if "shopify_location" in row:
            extra["shopify_location"] = row.get("shopify_location")
        if "client" in row:
            extra["client"] = row.get("client")
        elif getattr(product, "client_id", None):
            extra["client_id"] = product.client_id
        applied.append(
            set_on_hand(product, location, int(row.get("quantity") or 0), **extra)
        )
    if create_default and not applied:
        applied.append(set_on_hand(product, Location.get_default_location(), 0))
    return applied


class ProductVariantOrderRowSerializer(serializers.Serializer):
    id = serializers.IntegerField(min_value=1)
    order = serializers.IntegerField(min_value=0, max_value=32767)


class ProductVariantSerializer(ClientProductNameSerializer):
    id = serializers.IntegerField(required=False)
    location_qty_mismatch = serializers.IntegerField(read_only=True)
    inventory_locations = InventoryLocationSerializer(many=True, required=False)
    quantity = serializers.SerializerMethodField(read_only=True)
    reserved_quantity = serializers.IntegerField(read_only=True)
    available_quantity = serializers.IntegerField(read_only=True)
    count_children = serializers.IntegerField(read_only=True)

    representor_serializers = {"client": InventoryClientSerializer}

    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent", "client"]
        read_only_fields = ["location_qty_mismatch"]

    def get_quantity(self, instance):
        if (quantity := getattr(instance, "quantity", None)) is not None:
            return quantity
        prefetched = getattr(instance, "_prefetched_objects_cache", {})
        if (locations := prefetched.get("inventory_locations")) is not None:
            return sum(location.quantity for location in locations)
        return (
            instance.inventory_locations.aggregate(total=Sum("quantity"))["total"] or 0
        )

    def to_representation(self, instance):
        return super().to_representation(instance)


@extend_schema_serializer(
    examples=[
        OpenApiExample(
            "Variants",
            value={
                "name": "T-Shirt",
                "sku": "TSHIRT-BASE",
                "category": "Apparel",
                "variants": [
                    {
                        "name": "T-Shirt / Small",
                        "sku": "TSHIRT-S",
                        "unit_price": "25.00",
                        "unit_cost": "10.00",
                        "inventory_locations": [
                            {
                                "location": 1,
                                "quantity": 6,
                                "shopify_integration": [
                                    {
                                        "id": "SHOPIFY LOCATION ID",
                                        "quantity": 6,
                                    }
                                ],
                            },
                            {
                                "location": 2,
                                "quantity": 4,
                                "shopify_integration": [
                                    {
                                        "id": "SHOPIFY LOCATION ID",
                                        "quantity": 4,
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "name": "T-Shirt / Medium",
                        "sku": "TSHIRT-M",
                        "unit_price": "25.00",
                        "unit_cost": "10.00",
                        "inventory_locations": [
                            {
                                "location": 1,
                                "quantity": 6,
                                "shopify_integration": [
                                    {
                                        "id": "SHOPIFY LOCATION ID",
                                        "quantity": 6,
                                    }
                                ],
                            },
                            {
                                "location": 2,
                                "quantity": 2,
                                "shopify_integration": [
                                    {
                                        "id": "SHOPIFY LOCATION ID",
                                        "quantity": 2,
                                    }
                                ],
                            },
                        ],
                    },
                ],
            },
            request_only=True,
        ),
        OpenApiExample(
            "Create product without variants",
            value={
                "name": "Sticker Pack",
                "sku": "STICKER-001",
                "unit_price": "5.00",
                "unit_cost": "1.00",
                "inventory_locations": [
                    {
                        "location": 1,
                        "quantity": 6,
                        "shopify_integration": [
                            {
                                "id": "SHOPIFY LOCATION ID",
                                "quantity": 6,
                            }
                        ],
                    },
                    {
                        "location": 2,
                        "quantity": 2,
                        "shopify_integration": [
                            {
                                "id": "SHOPIFY LOCATION ID",
                                "quantity": 2,
                            }
                        ],
                    },
                ],
            },
            request_only=True,
        ),
    ]
)
class ProductSerializer(ProductVariantSerializer):
    variants = ProductVariantSerializer(many=True, required=False)
    quantity = serializers.IntegerField(read_only=True)

    @property
    def representor_serializers(self):
        from purchase_order.serializers.vendor import VendorMiniSerializer

        return {"supplier": VendorMiniSerializer}

    class Meta:
        model = Product
        fields = "__all__"
        read_only_fields = ["quantity", "location_qty_mismatch"]

    def get_quantity(self, instance):
        if (quantity := getattr(instance, "quantity", None)) is not None:
            return quantity
        prefetched = getattr(instance, "_prefetched_objects_cache", {})
        if (locations := prefetched.get("inventory_locations")) is not None:
            return sum(location.quantity for location in locations)
        return (
            instance.inventory_locations.aggregate(total=Sum("quantity"))["total"] or 0
        )

    def _upsert_variants(self, instance, variants_data):
        if variants_data is None:
            return []
        if variants_data == []:
            instance.variants.all().delete()
            return []

        existing_variants = instance.variants.in_bulk()
        changed_variants = []

        for data in variants_data:
            variant_data = data.copy()
            location_rows = variant_data.pop("inventory_locations", None)
            variant_id = variant_data.pop("id", None)
            variant = existing_variants.pop(variant_id, None)
            creating = variant is None
            if variant is None:
                variant = Product(parent=instance)

            variant_data.setdefault("client", instance.client)
            for attr, value in variant_data.items():
                setattr(variant, attr, value)

            variant.save()
            applied = apply_inventory_locations(
                variant, location_rows, create_default=creating
            )
            if applied:
                setattr(variant, "_inventory_locations", applied)
                changed_variants.append(variant)

        instance.variants.filter(id__in=existing_variants.keys()).delete()
        return changed_variants

    @atomic
    def create(self, validated_data):
        variants_data = validated_data.pop("variants", [])
        location_rows = validated_data.pop("inventory_locations", None)

        if not variants_data:
            variants_data = [
                {
                    "name": "Default Title",
                    "inventory_locations": location_rows,
                    "sku": validated_data.get("sku"),
                    "unit_price": validated_data.get("unit_price"),
                    "unit_cost": validated_data.get("unit_cost"),
                    "color": validated_data.get("color"),
                }
            ]

        product = Product.objects.create(**validated_data)
        self._upsert_variants(product, variants_data)
        return product

    @atomic
    def update(self, instance, validated_data):
        variants_data = validated_data.pop("variants", None)
        location_rows = validated_data.pop("inventory_locations", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        self._upsert_variants(instance, variants_data)
        if location_rows is not None:
            apply_inventory_locations(instance, location_rows)
        return instance


class ListProductSerializer(ClientProductNameSerializer):
    # class ListProductVariantSerializer(BaseModelSerializer):
    #     class Meta:
    #         model = Product
    #         fields = ["id", "name", "sku", "unit_price", "unit_cost", "image", "colors"]

    supplier = VendorMiniSerializer(read_only=True)
    count_variant = serializers.ReadOnlyField()
    total_quantity = serializers.SerializerMethodField()
    reserved_quantity = serializers.SerializerMethodField()
    available_quantity = serializers.SerializerMethodField()

    def get_total_quantity(self, instance):
        return int(
            getattr(instance, "aggregated_total_quantity", instance.total_quantity) or 0
        )

    def get_reserved_quantity(self, instance):
        return int(
            getattr(
                instance,
                "total_reserved_quantity",
                instance.reserved_quantity,
            )
            or 0
        )

    def get_available_quantity(self, instance):
        return self.get_total_quantity(instance) - self.get_reserved_quantity(instance)

    # variants = ListProductVariantSerializer(many=True, read_only=True)

    class Meta:
        fields = [
            "id",
            "name",
            "display_name",
            "category",
            "supplier",
            "storefront_url",
            "image",
            "brand",
            "count_variant",
            "total_quantity",
            "reserved_quantity",
            "available_quantity",
            "unit_weight",
            "color",
            "created_at",
            "updated_at",
            "minimum_order_quantity",
        ]
        model = Product


class ListMiniProductSerializer(ClientProductNameSerializer):
    supplier = VendorMiniSerializer(read_only=True)

    class Meta:
        fields = "__all__"
        model = Product


class ProductOnlyMiniSerializer(ClientProductNameSerializer):
    representor_serializers = {"supplier": VendorMiniSerializer}

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "display_name",
            "sku",
            "image",
            "brand",
            "category",
            "supplier",
            "unit_weight",
            "color",
            "minimum_order_quantity",
        ]


class ProductVariantOnlyMiniSerializer(ClientProductNameSerializer):
    class Meta:
        model = Product
        fields = ["id", "name", "display_name", "sku", "image", "unit_weight", "color"]


class ProductVariantWithParentMiniSerializer(ProductVariantOnlyMiniSerializer):
    representor_serializers = {
        "parent": ProductVariantOnlyMiniSerializer,
    }

    class Meta(ProductVariantOnlyMiniSerializer.Meta):
        fields = [*ProductVariantOnlyMiniSerializer.Meta.fields, "parent"]


class ListFinishedProductSerializer(ProductVariantOnlyMiniSerializer):
    @property
    def representor_serializers(self):
        from client.serializers import CompanySerializer

        return {
            "parent": ProductVariantOnlyMiniSerializer,
            "client": InventoryClientSerializer,
            "company": CompanySerializer,
        }

    class Meta:
        model = FinishedProduct
        fields = [
            "id",
            "name",
            "display_name",
            "sku",
            "image",
            "unit_weight",
            "color",
            "client",
            "company",
            "parent",
            "unit_cost",
            "unit_price",
            "created_at",
            "updated_at",
            "minimum_order_quantity",
            "total_quantity",
            "reserved_quantity",
            "available_quantity",
        ]


class FinishedProductSerializer(ProductVariantSerializer):
    @property
    def representor_serializers(self):
        from client.serializers import CompanySerializer

        return {
            "parent": ProductVariantWithParentMiniSerializer,
            "client": InventoryClientSerializer,
            "company": CompanySerializer,
        }

    class Meta:
        model = FinishedProduct
        fields = "__all__"

    def validate(self, attrs):
        attrs = super().validate(attrs)

        if self.instance:
            company = attrs.get("company", self.instance.company)
            client = attrs.get("client", self.instance.client)
        else:
            company = attrs.get("company")
            client = attrs.get("client")

        if not company and not client:
            raise serializers.ValidationError(
                "Either company or client must be provided."
            )

        if company and client and client.company_id != company.pk:
            raise serializers.ValidationError(
                {"client": "Client must belong to the provided company."}
            )

        return attrs

    @atomic
    def create(self, validated_data):
        parent = validated_data.pop("parent")
        location_rows = validated_data.pop("inventory_locations", None)

        finished_product = FinishedProduct(
            **validated_data,
            parent=parent,
            variant_type=VariantTypeChoices.FINISHED,
        )
        finished_product.save()
        apply_inventory_locations(finished_product, location_rows, create_default=True)
        return finished_product

    @atomic
    def update(self, instance, validated_data):
        location_rows = validated_data.pop("inventory_locations", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if location_rows is not None:
            apply_inventory_locations(instance, location_rows)
        return instance


class ProductImageUploadSerializer(serializers.Serializer):
    image = serializers.ImageField()

    def save(self, **kwargs):
        product = self.context["target_product"]
        if product.image:
            product.image.delete(save=False)
        product.image = self.validated_data.get("image")
        product.save()
        self.instance = {
            "product": product,
            "image": product.image.url if product.image else None,
        }
        return self.instance

    def to_representation(self, instance):
        request = self.context.get("request")
        product = instance["product"]
        image_url = instance.get("image") or (
            product.image.url if product.image else None
        )
        if request and image_url:
            image_url = request.build_absolute_uri(image_url)
        return {"product": product.id, "image": image_url}


class ProductBasicInfoSerializer(BaseModelSerializer):
    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "display_name",
            "sku",
            "image",
            "unit_weight",
            "color",
            "minimum_order_quantity",
            "unit_price",
        ]


class InventoryReservationSerializer(BaseModelSerializer):
    """Read-only view of location-level holds and incoming quantities."""

    location = LocationSerializer(source="inventory_location.location", read_only=True)
    source_type = serializers.SerializerMethodField()
    source_label = serializers.SerializerMethodField()
    restock_suggestion = serializers.IntegerField(
        source="restock_suggestion_item.restock_suggestion_id",
        read_only=True,
        default=None,
    )
    representor_serializers = {
        "product": ProductBasicInfoSerializer,
        "inventory_location": InventoryLocationSerializer,
    }

    class Meta:
        model = InventoryReservation
        fields = "__all__"
        read_only_fields = [
            "id",
            "location",
            "product",
            "kind",
            "status",
            "released_at",
            "note",
            "restock_suggestion_item",
            "restock_suggestion",
            "customer_order_item",
            "purchase_order_item",
            "source_type",
            "source_label",
            "created_at",
            "updated_at",
        ]

    def get_source_type(self, obj: InventoryReservation) -> str | None:
        for field in InventoryReservation.SOURCE_FIELDS:
            if getattr(obj, f"{field}_id", None):
                return field
        return None

    def get_source_label(self, obj: InventoryReservation) -> str | None:
        if obj.restock_suggestion_item_id:
            item = obj.restock_suggestion_item
            return (
                f"Restock suggestion #{item.restock_suggestion_id} "
                f"item #{obj.restock_suggestion_item_id}"
            )
        if obj.customer_order_item_id:
            order = getattr(obj.customer_order_item, "order", None)
            code = getattr(order, "code", None) or f"CO #{getattr(order, 'pk', '')}"
            return f"{code} item #{obj.customer_order_item_id}"
        if obj.purchase_order_item_id:
            order = getattr(obj.purchase_order_item, "order", None)
            code = (
                getattr(order, "po_number", None) or f"PO #{getattr(order, 'pk', '')}"
            )
            return f"{code} item #{obj.purchase_order_item_id}"
        return None


class IncomingReservationAcceptSerializer(serializers.Serializer):
    """Optional quantity for accepting an incoming reservation.

    Omit ``quantity`` to accept the full remaining amount.
    """

    quantity = serializers.IntegerField(required=False, min_value=1)


class InventoryReservationMiniSerializer(BaseModelSerializer):
    location = LocationSerializer(source="inventory_location.location", read_only=True)
    representor_serializers = {
        "product": ProductBasicInfoSerializer,
    }

    class Meta:
        model = InventoryReservation
        fields = [
            "id",
            "quantity",
            "status",
            "released_at",
            "note",
            "product",
            "location",
        ]


class VendorServiceBasicSerializer(BaseModelSerializer):
    representor_serializers = {"vendor": VendorMiniSerializer}

    class Meta:
        model = VendorService
        fields = ["id", "name", "vendor"]


class FinishedProductServiceSerializer(BaseModelSerializer):
    """Ordered vendor service attached to a finished product."""

    product = serializers.PrimaryKeyRelatedField(queryset=Product.objects.all())
    representor_serializers = {
        "product": ProductBasicInfoSerializer,
        "service": VendorServiceBasicSerializer,
    }

    class Meta:
        model = FinishedProductService
        fields = [
            "id",
            "product",
            "service",
            "ordering",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate_product(self, product: Product) -> Product:
        if product.variant_type != VariantTypeChoices.FINISHED:
            raise serializers.ValidationError(
                "Service links can only be attached to finished products."
            )
        return product
