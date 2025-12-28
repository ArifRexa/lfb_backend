from rest_framework import serializers
from drf_spectacular.utils import OpenApiExample, extend_schema_serializer
from app.utils.serializers import BaseModelSerializer
from inventory.models import InventoryLocation, Location, Product, StockMovement
from user.serializers import UserBasicInfoSerializer


class LocationSerializer(BaseModelSerializer):
    class Meta:
        model = Location
        fields = "__all__"


class InventoryLocationSerializer(BaseModelSerializer):
    representor_serializers = {"location": LocationSerializer}

    class Meta:
        model = InventoryLocation
        fields = "__all__"
        extra_kwargs = {"product": {"required": False}}


class MiniProductSerializer(BaseModelSerializer):
    inventory_locations = InventoryLocationSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = ["id", "name", "unit_price", "unit_cost", "sku", "inventory_locations"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        depth = self.context.get("depth", 1)
        if depth > 5:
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


class StockMovementSerializer(BaseModelSerializer):
    class MovementInventoryLocationSerializer(BaseModelSerializer):
        quantity_delta = serializers.IntegerField()

        class Meta:
            model = InventoryLocation
            fields = ["id", "location", "quantity_delta", "shopify_integration"]

    location_changes = MovementInventoryLocationSerializer(many=True)

    representor_serializers = {
        "product": MiniProductSerializer,
        "staff": UserBasicInfoSerializer,
    }

    class Meta:
        model = StockMovement
        fields = "__all__"
        extra_kwargs = {
            "product": {"required": False},
        }
        read_only_fields = ["quantity_before", "quantity_after"]

    def get_stock_movement_instance(self, validated_data={}):
        if not validated_data:
            self.is_valid(raise_exception=True)
        validated_data = validated_data or self.validated_data
        product = validated_data.get("product")
        if not product:
            raise serializers.ValidationError(
                {"product": "This field is required to create StockMovement."}
            )
        location_changes_data = validated_data.pop("location_changes", [])
        stock_movement = StockMovement(**validated_data)
        stock_movement.location_changes = [
            InventoryLocation(**location_data | {"product": product})
            for location_data in location_changes_data
        ]
        stock_movement.clean()
        return stock_movement

    def create(self, validated_data):
        return self.get_stock_movement_instance(validated_data).save()


class ProductVariantSerializer(BaseModelSerializer):
    location_qty_mismatch = serializers.IntegerField(read_only=True)
    inventory_locations = InventoryLocationSerializer(many=True, read_only=True)

    stock_movement = StockMovementSerializer(write_only=True)

    representor_serializers = {"client": UserBasicInfoSerializer}

    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent", "client"]
        read_only_fields = ["quantity", "location_qty_mismatch"]

    @staticmethod
    def _upsert_locations(product: Product, locations_data):
        if locations_data is None:
            return

        if locations_data == []:
            InventoryLocation.objects.filter(product=product).delete()
            return

        to_update = []
        to_create = []

        existing_ids = [
            location.get("id")
            for location in locations_data
            if location.get("id") is not None
        ]
        existing_locations = (
            InventoryLocation.objects.filter(product=product, id__in=existing_ids)
            if existing_ids
            else InventoryLocation.objects.none()
        )
        existing_map = {loc.id: loc for loc in existing_locations}

        for location in locations_data:
            loc_id = location.get("id")
            location = {k: v for k, v in location.items() if k != "id"}

            if loc_id and loc_id in existing_map:
                loc_obj = existing_map[loc_id]
                for attr, value in location.items():
                    setattr(loc_obj, attr, value)
                to_update.append(loc_obj)
            else:
                to_create.append(InventoryLocation(**location | {"product": product}))

        if to_update:
            InventoryLocation.objects.bulk_update(to_update, ["quantity", "location"])
        if to_create:
            InventoryLocation.objects.bulk_create(to_create)

    def create(self, validated_data):
        locations_data = validated_data.pop("inventory_locations", [])
        product = Product.objects.create(**validated_data)
        if locations_data:
            InventoryLocation.objects.bulk_create(
                [
                    InventoryLocation(**location | {"product": product})
                    for location in locations_data
                ]
            )
        return product

    def update(self, instance, validated_data):
        locations_data = validated_data.pop("inventory_locations", None)
        validated_data.pop("variants", None)  # ignore nested variants on updates here

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if locations_data is not None:
            self._upsert_locations(instance, locations_data)
        return instance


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
                        "stock_movement": {
                            "movement_type": "adjustment",
                            "quantity_delta": 10,
                            "note": "Initial stock for small size",
                            "location_changes": [
                                {
                                    "location": 1,
                                    "quantity_delta": 6,
                                    "shopify_integration": [
                                        {
                                            "id": "SHOPIFY LOCATION ID",
                                            "quantity": 6,
                                        }
                                    ],
                                },
                                {
                                    "location": 2,
                                    "quantity_delta": 4,
                                    "shopify_integration": [
                                        {
                                            "id": "SHOPIFY LOCATION ID",
                                            "quantity": 4,
                                        }
                                    ],
                                },
                            ],
                        },
                    },
                    {
                        "name": "T-Shirt / Medium",
                        "sku": "TSHIRT-M",
                        "unit_price": "25.00",
                        "unit_cost": "10.00",
                        "stock_movement": {
                            "movement_type": "adjustment",
                            "quantity_delta": 8,
                            "note": "Initial stock for medium size",
                            "location_changes": [
                                {
                                    "location": 1,
                                    "quantity_delta": 6,
                                    "shopify_integration": [
                                        {
                                            "id": "SHOPIFY LOCATION ID",
                                            "quantity": 6,
                                        }
                                    ],
                                },
                                {
                                    "location": 2,
                                    "quantity_delta": 2,
                                    "shopify_integration": [
                                        {
                                            "id": "SHOPIFY LOCATION ID",
                                            "quantity": 2,
                                        }
                                    ],
                                },
                            ],
                        },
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
                "stock_movement": {
                    "movement_type": "adjustment",
                    "quantity_delta": 8,
                    "note": "Initial stock",
                    "location_changes": [
                        {
                            "location": 1,
                            "quantity_delta": 6,
                            "shopify_integration": [
                                {
                                    "id": "SHOPIFY LOCATION ID",
                                    "quantity": 6,
                                }
                            ],
                        },
                        {
                            "location": 2,
                            "quantity_delta": 2,
                            "shopify_integration": [
                                {
                                    "id": "SHOPIFY LOCATION ID",
                                    "quantity": 2,
                                }
                            ],
                        },
                    ],
                },
            },
            request_only=True,
        ),
    ]
)
class ProductSerializer(ProductVariantSerializer):
    variants = ProductVariantSerializer(many=True, required=False)
    stock_movement = StockMovementSerializer(write_only=True, required=False)

    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent"]
        read_only_fields = ["quantity", "location_qty_mismatch"]

    def validate_stock_movement(self, value):
        if not value and not self.initial_data.get("variants"):
            raise serializers.ValidationError(
                "This field is required when no variants are provided."
            )
        return value

    def validate(self, attrs):
        # if not attrs.get("variants") and not attrs.get("stock_movement"):
        #     raise serializers.ValidationError(
        #         {
        #             "stock_movement": "This field is required when no variants are provided."
        #         }
        #     )
        return super().validate(attrs)

    # @staticmethod
    # def _build_default_location(product: Product) -> InventoryLocation:
    #     return InventoryLocation(
    #         product=product,
    #         quantity=product.quantity,
    #         location=InventoryLocation._meta.get_field("location").get_default(),
    #     )

    # @classmethod
    # def _ensure_default_locations(cls, products: list[Product]) -> None:
    #     if not products:
    #         return
    #     product_ids = [product.id for product in products if product.id]
    #     existing_ids = set(
    #         InventoryLocation.objects.filter(product_id__in=product_ids).values_list(
    #             "product_id", flat=True
    #         )
    #     )
    #     to_create = [
    #         cls._build_default_location(product)
    #         for product in products
    #         if product.id not in existing_ids
    #     ]
    #     if to_create:
    #         InventoryLocation.objects.bulk_create(to_create)

    # def _upsert_variants(self, parent: Product, variants_data):
    #     if variants_data is None:
    #         return
    #     if variants_data == []:
    #         Product.objects.filter(parent=parent).delete()
    #         return
    #     existing_variants = {variant.id: variant for variant in parent.variants.all()}
    #     to_update: list[tuple[Product, list | None]] = []
    #     to_create: list[tuple[Product, list | None]] = []
    #     update_fields: set[str] = set()

    #     for variant_data in variants_data:
    #         variant_locations = variant_data.pop("inventory_locations", None)
    #         variant_id = variant_data.pop("id", None)

    #         if variant_id and variant_id in existing_variants:
    #             variant = existing_variants[variant_id]
    #             for attr, value in variant_data.items():
    #                 if attr in ("parent", "client"):
    #                     continue
    #                 setattr(variant, attr, value)
    #                 update_fields.add(attr)
    #             to_update.append((variant, variant_locations))
    #         else:
    #             variant_data.setdefault("client", parent.client)
    #             to_create.append(
    #                 (Product(parent=parent, **variant_data), variant_locations)
    #             )

    #     if to_update and update_fields:
    #         Product.objects.bulk_update(
    #             [variant for variant, _ in to_update], list(update_fields)
    #         )
    #     variants_needing_default = []
    #     for variant, variant_locations in to_update:
    #         if variant_locations is not None:
    #             self._upsert_locations(variant, variant_locations)
    #         if not variant_locations:
    #             variants_needing_default.append(variant)

    #     if to_create:
    #         created_variants = Product.objects.bulk_create(
    #             [variant for variant, _ in to_create]
    #         )
    #         created_needing_default = []
    #         for created_variant, (_, variant_locations) in zip(
    #             created_variants, to_create
    #         ):
    #             if variant_locations is not None:
    #                 self._upsert_locations(created_variant, variant_locations)
    #             if not variant_locations:
    #                 created_needing_default.append(created_variant)
    #         if created_needing_default:
    #             InventoryLocation.objects.bulk_create(
    #                 [
    #                     self._build_default_location(variant)
    #                     for variant in created_needing_default
    #                 ]
    #             )
    #     if variants_needing_default:
    #         self._ensure_default_locations(variants_needing_default)

    # def create(self, validated_data):
    #     variants_data = validated_data.pop("variants", [])
    #     locations_data = validated_data.pop("inventory_locations", [])
    #     product = Product.objects.create(**validated_data)
    #     location_objs = (
    #         [
    #             InventoryLocation(**location | {"product": product})
    #             for location in locations_data
    #         ]
    #         if locations_data
    #         else [self._build_default_location(product)]
    #     )
    #     for variant_data in variants_data:
    #         variant_locations = variant_data.pop("inventory_locations", [])
    #         variant_data.setdefault("client", product.client)
    #         variant = Product.objects.create(parent=product, **variant_data)
    #         if variant_locations:
    #             location_objs.extend(
    #                 [
    #                     InventoryLocation(**location | {"product": variant})
    #                     for location in variant_locations
    #                 ]
    #             )
    #         else:
    #             location_objs.append(self._build_default_location(variant))
    #     if location_objs:
    #         InventoryLocation.objects.bulk_create(location_objs)
    #     return product

    # def update(self, instance, validated_data):
    #     variants_data = validated_data.pop("variants", None)
    #     locations_data = validated_data.pop("inventory_locations", None)
    #     validated_data.pop("parent", None)

    #     for attr, value in validated_data.items():
    #         setattr(instance, attr, value)
    #     instance.save()

    #     if locations_data is not None:
    #         self._upsert_locations(product=instance, locations_data=locations_data)
    #     self._ensure_default_locations([instance])

    #     self._upsert_variants(parent=instance, variants_data=variants_data)
    #     return instance

    def create(self, validated_data):
        variants_data = validated_data.pop("variants", [])
        stock_movement_data = validated_data.pop("stock_movement", None)
        product = Product(**validated_data)
        if variants_data:
            product.save()
            stock_movement_serializer = StockMovementSerializer()
            for variant_data in variants_data:
                variant_stock_movement_data = variant_data.pop("stock_movement", None)
                variant_data.setdefault("client", product.client)
                variant = Product(**variant_data | {"parent": product})
                stock_movement_instance = (
                    stock_movement_serializer.get_stock_movement_instance(
                        validated_data=variant_stock_movement_data
                        | {"product": variant}
                    )
                )
                variant.quantity = stock_movement_instance.quantity_after
                variant.save()
                stock_movement_instance.product = variant  # assign saved product
                stock_movement_instance.save()
        else:
            stock_movement_instance = (
                StockMovementSerializer().get_stock_movement_instance(
                    validated_data=stock_movement_data | {"product": product}
                )
            )
            product.quantity = stock_movement_instance.quantity_after
            product.save()
            stock_movement_instance.product = (
                product  # assign saved product, if not provided, it will raise error
            )
            stock_movement_instance.save()
        return product
