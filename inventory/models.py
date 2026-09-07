from __future__ import annotations

import logging
import warnings
from collections import defaultdict
from typing import Collection, Iterable

from django.contrib.postgres.fields import ArrayField
from django.db import models, transaction
from django.db.models import (
    Case,
    Count,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from django.db.transaction import atomic
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError
from rest_framework.exceptions import ValidationError

from app.utils.fields import SchemaField
from app.utils.mixins.models import ModelManager, ModelMixin, ModelQuerySet
from inventory.constants import (
    MovementTypeChoices,
    ReservationKindChoices,
    ReservationStatusChoices,
    SourceChoices,
    VariantTypeChoices,
)
from inventory.integration.shopify import (
    SHOPIFY_INVENTORY_WEBHOOK_URL,
    ShopifyWebhookTopics,
    ensure_webhooks,
    get_access_token,
    iter_products,
    set_inventory_quantities,
    sync_product_with_variants,
)
from inventory.schemas import (
    DynamicQtyPriceSchema,
    InventoryLocationShopifyIntegrationSchema,
    ProductAdditionalInfo,
    ProductCaseInfoSchema,
    ProductShopifyIntegrationSchema,
)
from notification.constants import NotificationTypeChoices
from notification.models import Notification
from user.constants import UserRoleChoices
from user.models import ClientUser, User

logger = logging.getLogger(__name__)

SHOPIFY_INTEGRATION_SCHEMA = {
    "type": "object",
    "required": ["id", "last_sync_at"],
    "properties": {
        "id": {"type": ["string", "integer"]},
        "last_sync_at": {"type": "string", "format": "date-time"},
        "inventory_item_id": {"type": ["string", "integer", "null"]},
    },
    "additionalProperties": False,
}


class ProductModelQuerySet(ModelQuerySet):
    @staticmethod
    def _inventory_sum(filter_kwargs, group_field):
        return Coalesce(
            Subquery(
                InventoryLocation.objects.filter(**filter_kwargs)
                .values(group_field)
                .annotate(total=Sum("quantity", default=0))
                .values("total")[:1],
                output_field=IntegerField(),
            ),
            Value(0),
        )

    def with_mismatch_annotations(self):
        """
        - Annotate each product with `location_qty_mismatch`, the difference between
          `quantity` and summed `inventory_locations` quantities (positive means
          missing units, negative means overcount).
        """
        qty_own = self._inventory_sum({"product_id": OuterRef("pk")}, "product_id")
        qty_variants = self._inventory_sum(
            {"product__parent_id": OuterRef("pk")}, "product__parent_id"
        )
        qty_sub_variants = self._inventory_sum(
            {"product__parent__parent_id": OuterRef("pk")},
            "product__parent__parent_id",
        )
        return self.annotate(
            _qty_own=qty_own,
            _qty_variants=qty_variants,
            _qty_sub_variants=qty_sub_variants,
            quantity=Case(
                When(
                    parent__isnull=True,
                    then=F("_qty_variants") + F("_qty_sub_variants"),
                ),
                When(
                    parent__isnull=False,
                    then=F("_qty_own") + F("_qty_variants"),
                ),
                default=Value(0),
                output_field=IntegerField(),
            ),
            location_qty_mismatch=Case(
                When(
                    parent__isnull=True,
                    then=F("_qty_variants") + F("_qty_sub_variants") - F("_qty_own"),
                ),
                When(parent__isnull=False, then=F("_qty_variants")),
                default=Value(0),
                output_field=IntegerField(),
            ),
            aggregated_total_quantity=F("quantity"),
        )

    def with_parent_list_annotations(self):
        """
        Lightweight annotations for parent-product list endpoints.
        Skips qty_self, location_qty_mismatch, and the inventory_locations join
        used by with_mismatch_annotations().
        """
        qty_variants = self._inventory_sum(
            {"product__parent_id": OuterRef("pk")}, "product__parent_id"
        )
        qty_sub_variants = self._inventory_sum(
            {"product__parent__parent_id": OuterRef("pk")},
            "product__parent__parent_id",
        )
        variant_count = (
            Product.objects.filter(parent_id=OuterRef("pk"))
            .values("parent_id")
            .annotate(total=Count("id"))
            .values("total")[:1]
        )
        reserved_variants = (
            Product.objects.filter(parent_id=OuterRef("pk"))
            .values("parent_id")
            .annotate(total=Sum("reserved_quantity"))
            .values("total")[:1]
        )
        reserved_sub_variants = (
            Product.objects.filter(parent__parent_id=OuterRef("pk"))
            .values("parent__parent_id")
            .annotate(total=Sum("reserved_quantity"))
            .values("total")[:1]
        )
        return self.annotate(
            aggregated_total_quantity=qty_variants + qty_sub_variants,
            total_reserved_quantity=(
                F("reserved_quantity")
                + Coalesce(
                    Subquery(reserved_variants, output_field=IntegerField()),
                    Value(0),
                )
                + Coalesce(
                    Subquery(reserved_sub_variants, output_field=IntegerField()),
                    Value(0),
                )
            ),
            count_variant=Coalesce(
                Subquery(variant_count, output_field=IntegerField()),
                Value(0),
            ),
        )


class ProductModelManager(ModelManager):
    def get_queryset(self):
        return ProductModelQuerySet(self.model)

    def with_mismatch_annotations(self):
        return self.get_queryset().with_mismatch_annotations()

    def with_parent_list_annotations(self):
        return self.get_queryset().with_parent_list_annotations()

    # def bulk_create(self, objs: Iterable[Product], *args, **kwargs) -> list:
    #     to_create_stock_movements = []
    #     for obj in objs:
    #         if stock_movement := obj.build_stock_movement():
    #             to_create_stock_movements.append(stock_movement)
    #     products = super().bulk_create(objs, *args, **kwargs)
    #     StockMovement.objects.bulk_create(to_create_stock_movements)
    #     return products


class StockMovementManager(ModelManager):
    @atomic
    def bulk_create(self, objs: Iterable[StockMovement], *args, **kwargs) -> list:
        to_create_inventory_changes = []
        to_update_inventory_changes = []
        to_update_products = []
        for obj in objs:
            obj.clean()
            obj.product.quantity = obj.quantity_after
            to_update_products.append(obj.product)
            (
                to_create_inventory_changes,
                to_update_inventory_changes,
                to_delete_inventory_locations,
            ) = obj.get_location_adjustment_entities()
        created_items = super().bulk_create(objs, *args, **kwargs)
        InventoryLocation.objects.bulk_create(to_create_inventory_changes)
        InventoryLocation.objects.bulk_update(
            to_update_inventory_changes, fields=["quantity"]
        )
        return created_items


class InventoryLocationManager(ModelManager):
    def _group_inventory_quantities(self, items):
        grouped = defaultdict(int)
        for entry in items or []:
            key = (entry.get("inventoryItemId"), entry.get("locationId"))
            grouped[key] += int(entry.get("quantity") or 0)
        return [
            {"inventoryItemId": inv_id, "locationId": loc_id, "quantity": qty}
            for (inv_id, loc_id), qty in grouped.items()
        ]

    def set_shopify_inventory_changes(self, store_code, items):
        entries = self._group_inventory_quantities(items=items)
        set_inventory_quantities(store_code, entries)

    @atomic
    def bulk_create(
        self,
        objs: Iterable[InventoryLocation],
        shopify_store_code: str = "",
        update_shopify=True,
        *args,
        **kwargs,
    ) -> list:
        """
        Bulk create inventory location entries and optionally update Shopify.
        :param objs: List of InventoryLocation objects to create
        :param shopify_store_code: Shopify Store code to update
        :param update_shopify: Flag to determine if Shopify
        """

        update_shopify = False  # TODO: remove this line to enable Shopify inventory updates, as of 2026-08-20, we are not updating Shopify inventory

        shopify_inventory_items = []
        for obj in objs:
            if shopify_inventory_level := obj.get_shopify_quantity_change_models():
                shopify_inventory_items.extend(shopify_inventory_level)

        created_items = super().bulk_create(objs, *args, **kwargs)
        if update_shopify and shopify_inventory_items:
            try:
                self.set_shopify_inventory_changes(
                    store_code=shopify_store_code, items=shopify_inventory_items
                )
            except Exception as e:
                logging.error("Error syncing shopify")
        product_ids = {
            int(obj.product_id)
            for obj in created_items
            if getattr(obj, "product_id", None)
        }
        if product_ids:
            from inventory.services.reservation import recompute_product_reserved

            recompute_product_reserved(product_ids)
        return created_items

    def bulk_update(
        self,
        objs: Iterable,
        fields: Iterable[str],
        shopify_store_code: str = "",
        update_shopify=True,
        *args,
        **kwargs,
    ) -> int:
        field_set = set(fields)
        updated = super().bulk_update(objs, fields, *args, **kwargs)
        if "quantity" in field_set:
            product_ids = {
                int(obj.product_id) for obj in objs if getattr(obj, "product_id", None)
            }
            if product_ids:
                from inventory.services.reservation import recompute_product_reserved

                recompute_product_reserved(product_ids)
        return updated

    def bulk_delete(
        self,
        objs: Iterable[InventoryLocation],
        shopify_store_code: str = "",
        update_shopify=True,
    ):
        objs = list(objs)
        product_ids = {
            int(obj.product_id) for obj in objs if getattr(obj, "product_id", None)
        }
        for obj in objs:
            obj.delete()
        if product_ids:
            from inventory.services.reservation import recompute_product_reserved

            recompute_product_reserved(product_ids)


class FinishedProductManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(variant_type=VariantTypeChoices.FINISHED)

    def bulk_create(
        self,
        objs: Iterable,
        *args,
        **kwargs,
    ):
        for obj in objs:
            obj.variant_type = VariantTypeChoices.FINISHED
        return super().bulk_create(objs, *args, **kwargs)


class Product(ModelMixin):
    _old_quantity = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_quantity = self.quantity

    company = models.ForeignKey(
        "client.Company",
        on_delete=models.SET_NULL,
        related_name="products",
        blank=True,
        null=True,
        db_index=True,
    )
    client = models.ForeignKey(
        ClientUser,
        on_delete=models.SET_NULL,
        related_name="products",
        blank=True,
        null=True,
        db_index=True,
    )
    name = models.CharField(
        max_length=512,
        db_index=True,
    )
    display_name = models.CharField(
        max_length=512,
        blank=True,
        default="",
        help_text="Display name for the product, for the Client's display purposes",
    )
    parent = models.ForeignKey(
        "self",
        blank=True,
        null=True,
        on_delete=models.CASCADE,
        related_name="variants",
        db_index=True,
    )
    order = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Display order for variants under a parent product.",
    )
    color = models.CharField(max_length=255, default="", blank=True, db_index=True)
    image = models.ImageField(upload_to="inventory/products", null=True, blank=True)
    sku = models.CharField(
        max_length=512,
        default="",
        blank=True,
        db_index=True,
    )
    # quantity = models.PositiveIntegerField(default=0, editable=False)
    alert_on_quantity = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="if the quantity reaches this value, generate notification and task",
    )
    unit_cost = models.DecimalField(
        blank=True,
        null=True,
        decimal_places=3,
        max_digits=16,
        help_text="Cost per unit of the product",
    )
    unit_price = models.DecimalField(
        blank=True,
        null=True,
        decimal_places=3,
        max_digits=16,
        help_text="Selling price per unit of the product",
    )
    category = models.CharField(max_length=512, default="", blank=True, db_index=True)
    shopify_integration = SchemaField(
        schema=ProductShopifyIntegrationSchema, null=True, blank=True
    )
    brand = models.CharField(
        max_length=255,
        blank=True,
        default="",
        db_index=True,
    )
    colors = ArrayField(
        base_field=models.CharField(max_length=255), blank=True, default=list
    )

    supplier = models.ForeignKey(
        "purchase_order.Vendor",
        on_delete=models.CASCADE,
        related_name="products",
        null=True,
        blank=True,
        db_index=True,
    )

    unit_weight = models.DecimalField(
        blank=True,
        null=True,
        decimal_places=3,
        max_digits=16,
        help_text="Weight per unit of the product",
    )

    additional_info = models.JSONField(
        default=dict,
        help_text="additional product information",
        blank=True,
        null=True,
    )
    storefront_url = models.URLField(blank=True, null=True, db_index=True)

    variant_type = models.CharField(
        max_length=255,
        choices=VariantTypeChoices.choices,
        blank=True,
        default="",
        help_text="blank '' (default for existing variants) or 'finished'",
    )

    minimum_order_quantity = models.PositiveIntegerField(
        default=1,
        help_text="Minimum order quantity for the product",
    )

    reserved_quantity = models.PositiveIntegerField(
        default=0,
        editable=False,
        help_text="Quantity reserved by pending restock suggestions",
    )
    total_quantity = models.PositiveIntegerField(
        default=0,
        editable=False,
        help_text=(
            "On-hand units across this product's inventory locations. "
            "Maintained by inventory.services.reservation."
        ),
    )
    available_quantity = models.GeneratedField(
        expression=F("total_quantity") - F("reserved_quantity"),
        output_field=models.PositiveIntegerField(),
        db_persist=True,
    )

    case_info = SchemaField(
        schema=ProductCaseInfoSchema,
        help_text="Case information for the product",
        blank=True,
        null=True,
    )

    dynamic_cost = ArrayField(
        help_text="qty based cost data",
        base_field=SchemaField(schema=DynamicQtyPriceSchema),
        blank=True,
        null=True,
        default=list,
    )

    objects: ProductModelManager = ProductModelManager()

    def clean_client(self, value: ClientUser | None):
        if value and not self.company:
            self.company = value.company
        return value

    def save(self, *args, **kwargs):
        self._validate_additional_info()
        instance = super().save(*args, **kwargs)
        # fire low stock alerts only when the quantity actually dropped and is now at/below the alert threshold
        # if (
        #     self._old_quantity is not None
        #     and self.alert_on_quantity is not None
        #     and self.quantity < self._old_quantity
        #     and self.quantity <= self.alert_on_quantity
        # ):
        #     self._handle_low_stock_alert()
        # if stock_movement := self.build_stock_movement():
        #     stock_movement.save(update_product=False)
        return instance

    # def delete(self, *args, **kwargs):
    #     self.is_active = False
    #     self.save()
    #     return self

    def _validate_additional_info(self):
        if self.additional_info is None:
            return
        if not isinstance(self.additional_info, dict):
            raise ValidationError(
                {"additional_info": "Must be an object/dict or null."}
            )
        try:
            self.additional_info = ProductAdditionalInfo(
                **self.additional_info
            ).to_storage()
        except PydanticValidationError as exc:
            raise ValidationError({"additional_info": exc.errors()})

    def _handle_low_stock_alert(self):
        # if stock is lower than or equal to the `alert_on_quantity`, add task and notification for the `PRODUCTION_LEAD`s and add task
        managers = User.objects.filter(
            role=UserRoleChoices.PRODUCTION_LEAD,
            is_active=True,
        ).order_by("id")

        if not managers:
            logger.info(
                "Low stock alert skipped for product %s (%s): no active product manager found",
                self.pk,
                self.name,
            )
            return

        self._create_low_stock_task_and_notification(managers)

    @property
    def quantity(self) -> int:
        if (cached := self.__dict__.get("quantity")) is not None:
            return int(cached or 0)
        if (cached := getattr(self, "_quantity_cache", None)) is not None:
            return int(cached or 0)
        if (locations := getattr(self, "_inventory_locations", None)) is not None:
            total = sum(int(location.quantity or 0) for location in locations)
            self._quantity_cache = total
            return total

        prefetched = getattr(self, "_prefetched_objects_cache", {})
        if self.parent_id is None:
            if (variants := prefetched.get("variants")) is not None:
                total = 0
                for variant in variants:
                    if (variant_cached := variant.__dict__.get("quantity")) is not None:
                        total += int(variant_cached or 0)
                        continue
                    variant_prefetched = getattr(
                        variant, "_prefetched_objects_cache", {}
                    )
                    if (
                        variant_locations := variant_prefetched.get(
                            "inventory_locations"
                        )
                    ) is not None:
                        total += sum(
                            int(location.quantity or 0)
                            for location in variant_locations
                        )
                        continue
                    total = None
                    break
                if total is not None:
                    self._quantity_cache = total
                    return total
        else:
            if (locations := prefetched.get("inventory_locations")) is not None:
                total = sum(int(location.quantity or 0) for location in locations)
                self._quantity_cache = total
                return total

        if not self.pk:
            return 0
        if self.parent_id is None:
            total = (
                InventoryLocation.objects.filter(
                    Q(product__parent_id=self.id)
                    | Q(product__parent__parent_id=self.id)
                )
                .aggregate(total=Sum("quantity"))
                .get("total")
                or 0
            )
        else:
            total = (
                InventoryLocation.objects.filter(
                    Q(product_id=self.id) | Q(product__parent_id=self.id)
                )
                .aggregate(total=Sum("quantity"))
                .get("total")
                or 0
            )
        self._quantity_cache = int(total or 0)
        return self._quantity_cache

    @quantity.setter
    def quantity(self, value: int | None) -> None:
        if value is None:
            self._quantity_cache = 0
            self.__dict__["quantity"] = 0
            return
        self._quantity_cache = int(value)
        self.__dict__["quantity"] = self._quantity_cache

    # @property
    # def available_quantity(self) -> int:
    #     return self.quantity - self.reserved_quantity

    def _create_low_stock_task_and_notification(self, managers):
        from project.models import Task

        description = (
            f"Inventory for {self.name} dropped below the alert threshold "
            f"({self.quantity}/{self.alert_on_quantity}). Please investigate and restock."
        )

        with transaction.atomic():
            Task.objects.create(
                name=f"Restock {self.parent.name + ': ' + self.name if self.parent else self.name}",
                description=description,
                assignee=managers.first() if managers else None,
            )
            Notification.add_notification(
                title=f"Low stock alert: {self.name}",
                message=description,
                notification_type=NotificationTypeChoices.LOW_STOCK_ALERT,
                content_object=self,
                recipients=managers,
            )

    def build_stock_movement(
        self,
        movement_type: MovementTypeChoices = MovementTypeChoices.ADJUSTMENT,
        performed_at=timezone.now(),
        source: SourceChoices = SourceChoices.SYSTEM,
        quantity_delta: int | None = None,
        note="",
        staff=None,
    ):
        warnings.warn("use StockMovement with InventoryLocation")
        old_quantity = 0 if self._old_quantity is None else self._old_quantity
        if quantity_delta is not None:
            quantity_after = old_quantity + quantity_delta
        else:
            quantity_delta = self.quantity - old_quantity
            quantity_after = self.quantity
        if quantity_after != old_quantity:
            return StockMovement(
                product=self,
                quantity_before=old_quantity,
                quantity_after=quantity_after,
                quantity_delta=quantity_delta,
                movement_type=movement_type,
                note=note,
                source=source,
                performed_at=performed_at,
                staff=staff,
            )

    @classmethod
    def sync_shopify_inventory_for_client(
        cls,
        client: ClientUser,
        *,
        register_webhook: bool = True,
        callback_url: str | None = None,
        access_token: str | None = None,
        limit: int = 100,
    ) -> dict:
        if not client.is_shopify_inventory or not client.shopify_store_code:
            raise ValidationError(
                "Client must have Shopify inventory enabled with a store code."
            )

        store_code = client.shopify_store_code.strip().lower()
        token = access_token or get_access_token(store_code=store_code)

        if register_webhook:
            ensure_webhooks(
                store_code,
                token,
                topics=[ShopifyWebhookTopics.INVENTORY_UPDATE],
                callback_url=SHOPIFY_INVENTORY_WEBHOOK_URL,
            )

        products_synced = 0
        variants_synced = 0
        for shopify_product in iter_products(store_code, token, limit=limit):
            _, variants = sync_product_with_variants(
                shopify_product,
                store_code,
                client=client,
            )
            products_synced += 1
            variants_synced += len(variants)

        return {
            "store_code": store_code,
            "products_synced": products_synced,
            "variants_synced": variants_synced,
        }


class Location(ModelMixin):
    name = models.CharField(
        max_length=255,
        unique=True,
        help_text="Name of the physical location (e.g., Warehouse A, Shelf B2)",
    )
    ordering = models.PositiveIntegerField(
        default=0,
        help_text="Ordering index for displaying locations in a specific order",
        blank=True,
    )
    length = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Usable length of the location in inches",
    )
    width = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Usable width of the location in inches",
    )
    height = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Usable height of the location in inches",
    )
    max_weight = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Maximum weight capacity of the location in pounds (lbs)",
    )

    @property
    def has_dimensions(self) -> bool:
        return all(
            value is not None and value > 0
            for value in (self.length, self.width, self.height)
        )

    @property
    def capacity_volume(self) -> float | None:
        """Usable volume in cubic inches, or None when dimensions are unknown."""
        if not self.has_dimensions:
            return None
        return float(self.length) * float(self.width) * float(self.height)

    @classmethod
    def get_default_location(cls) -> Location:
        location, _ = cls.objects.get_or_create(
            name="Unassigned", defaults={"ordering": 1}
        )
        return location

    def save(self, *args, **kwargs) -> None:
        if not self.pk:
            last_ordering = (
                Location.objects.aggregate(max_ordering=models.Max("ordering"))[
                    "max_ordering"
                ]
                or 0
            )
            if self.ordering == 0:
                self.ordering = last_ordering + 1
        return super().save(*args, **kwargs)

    class Meta:
        ordering = ["ordering", "name"]


class InventoryLocation(ModelMixin):
    _old_quantity = None
    quantity_delta = 0

    def __init__(self, *args, **kwargs):
        if "quantity_delta" in kwargs:
            self.quantity_delta = kwargs.pop("quantity_delta")
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_quantity = self.quantity
        else:
            self._old_quantity = 0

    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="inventory_locations"
    )
    quantity = models.PositiveIntegerField()
    quantity_reserved = models.PositiveIntegerField(
        default=0,
        help_text=(
            "Derived: sum of active `reserved` InventoryReservation rows for this "
            "location. Maintained by inventory.services.reservation."
        ),
    )
    quantity_incoming = models.PositiveIntegerField(
        default=0,
        help_text=(
            "Derived: sum of active `incoming` InventoryReservation rows (open PO "
            "quantity expected at this location)."
        ),
    )
    quantity_available = models.GeneratedField(
        expression=models.F("quantity") - models.F("quantity_reserved"),
        output_field=models.PositiveIntegerField(),
        db_persist=True,
    )
    location = models.ForeignKey(
        Location, on_delete=models.CASCADE, related_name="inventory_locations"
    )
    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="Client that this inventory belongs to",
    )

    # shopify_location = models.CharField(
    #     max_length=255,
    #     default="",
    #     blank=True,
    #     help_text="Shopify location name where this inventory is stored",
    # )
    shopify_integration = SchemaField(
        schema=InventoryLocationShopifyIntegrationSchema, null=True, blank=True
    )
    objects = InventoryLocationManager()

    def get_shopify_quantity_change_models(
        self, shopify_store_code: str = ""
    ) -> list[dict] | None:
        # if not self.product.client or (
        #     self.product.client and not self.product.client.is_shopify_inventory
        # ):
        #     # no shopify integration for this product's client
        #     return
        # store_code = shopify_store_code or self.product.client.shopify_store_code
        # product_shopify_integration = (
        #     self.product.shopify_integration if self.product.shopify_integration else {}
        # )
        # inventory_item_id = (
        #     product_shopify_integration.get("inventory_item_id")
        #     if isinstance(product_shopify_integration, dict)
        #     else None
        # )
        # if not inventory_item_id and store_code:
        #     inventory_item_id = (
        #         product_shopify_integration.get(store_code, {}).get("inventory_item_id")
        #         if isinstance(product_shopify_integration, dict)
        #         else None
        #     )
        # if not inventory_item_id:
        #     # meaning, product is being created (probably)
        #     return [
        #         {
        #             "quantity": item.get("quantity"),
        #             "locationId": item.get("id"),
        #             # "compareQuantity": item.get("prev_quantity", 0),
        #         }
        #         for item in self.shopify_integration or []
        #     ]
        # return [
        #     {
        #         "inventoryItemId": inventory_item_id,
        #         "quantity": item.get("quantity"),
        #         "locationId": item.get("id"),
        #         # "compareQuantity": item.get("prev_quantity", 0),
        #     }
        #     for item in self.shopify_integration or []
        # ]
        return {}

    class Meta:
        unique_together = ("product", "location", "client")

    def save(self, *args, **kwargs) -> None:
        # instance = super().save(*args, **kwargs)
        # if shopify_quantity_change_models := self.get_shopify_quantity_change_models():
        #     set_inventory_quantities(
        #         store_code=self.product.client.shopify_store_code,
        #         quantities=shopify_quantity_change_models,
        #     )
        # is_shopify_inventory = getattr(
        #     self.product.client, "is_shopify_inventory", False
        # )
        # store_code = getattr(self.product.client, "shopify_store_code", "")
        # return InventoryLocation.objects.bulk_create(
        #     [self],
        #     shopify_store_code=store_code,
        #     update_shopify=is_shopify_inventory and bool(store_code),
        # )[0]
        super().save(*args, **kwargs)
        if self.product_id:
            from inventory.services.reservation import recompute_product_reserved

            recompute_product_reserved([self.product_id])

    def delete(self, *args, **kwargs):
        product_id = self.product_id
        result = super().delete(*args, **kwargs)
        if product_id:
            from inventory.services.reservation import recompute_product_reserved

            recompute_product_reserved([product_id])
        return result


class InventoryReservationQuerySet(ModelQuerySet):
    def active(self):
        return self.filter(status=ReservationStatusChoices.ACTIVE)

    def reserved(self):
        return self.filter(kind=ReservationKindChoices.RESERVED)

    def incoming(self):
        return self.filter(kind=ReservationKindChoices.INCOMING)


class InventoryReservationManager(ModelManager):
    queryset_class = InventoryReservationQuerySet

    def active(self):
        return self.get_queryset().active()

    def reserved(self):
        return self.get_queryset().reserved()

    def incoming(self):
        return self.get_queryset().incoming()


class InventoryReservation(ModelMixin):
    """Ledger row pinning a soft hold or an expected inbound quantity to a location.

    - ``kind=reserved``: outgoing hold from a restock suggestion line or a customer
      order item. Sums into ``InventoryLocation.quantity_reserved``.
    - ``kind=incoming``: open purchase-order quantity expected to land at the
      location. Sums into ``InventoryLocation.quantity_incoming``.

    Exactly one source FK is set per row. One row exists per
    (source, product, inventory_location); quantity is adjusted in place.
    Only ``status=active`` rows count toward the location counters. Never write
    the counters directly; go through ``inventory.services.reservation``.
    """

    inventory_location = models.ForeignKey(
        InventoryLocation,
        on_delete=models.CASCADE,
        related_name="reservations",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="reservations",
        help_text="Denormalized from inventory_location.product for aggregation",
    )
    kind = models.CharField(
        max_length=16,
        choices=ReservationKindChoices.choices,
        default=ReservationKindChoices.RESERVED,
    )
    quantity = models.PositiveIntegerField()
    status = models.CharField(
        max_length=16,
        choices=ReservationStatusChoices.choices,
        default=ReservationStatusChoices.ACTIVE,
    )
    released_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the row left the active state (released or fulfilled)",
    )
    note = models.CharField(max_length=512, blank=True, default="")

    restock_suggestion_item = models.ForeignKey(
        "client.RestockSuggestionItem",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="inventory_reservations",
    )
    customer_order_item = models.ForeignKey(
        "client.OrderItem",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="inventory_reservations",
    )
    purchase_order_item = models.ForeignKey(
        "purchase_order.OrderItem",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="inventory_reservations",
    )

    objects = InventoryReservationManager()

    SOURCE_FIELDS = (
        "restock_suggestion_item",
        "customer_order_item",
        "purchase_order_item",
    )

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        restock_suggestion_item__isnull=False,
                        customer_order_item__isnull=True,
                        purchase_order_item__isnull=True,
                    )
                    | Q(
                        restock_suggestion_item__isnull=True,
                        customer_order_item__isnull=False,
                        purchase_order_item__isnull=True,
                    )
                    | Q(
                        restock_suggestion_item__isnull=True,
                        customer_order_item__isnull=True,
                        purchase_order_item__isnull=False,
                    )
                ),
                name="inventoryreservation_exactly_one_source",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        kind=ReservationKindChoices.INCOMING,
                        purchase_order_item__isnull=False,
                    )
                    | Q(
                        kind=ReservationKindChoices.RESERVED,
                        purchase_order_item__isnull=True,
                    )
                ),
                name="inventoryreservation_kind_matches_source",
            ),
        ]
        indexes = [
            models.Index(
                fields=["inventory_location", "status"],
                name="invres_location_status_idx",
            ),
            models.Index(fields=["kind", "status"], name="invres_kind_status_idx"),
            models.Index(
                fields=["product", "kind", "status"],
                name="invres_product_kind_status_idx",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.kind}:{self.quantity} of product {self.product_id} "
            f"@ inventory_location {self.inventory_location_id} ({self.status})"
        )

    @property
    def source(self):
        for field in self.SOURCE_FIELDS:
            if getattr(self, f"{field}_id", None):
                return getattr(self, field)
        return None


class StockMovement(ModelMixin):
    location_changes: Collection[InventoryLocation] = []

    def __init__(self, *args, **kwargs) -> None:
        if "location_changes" in kwargs:
            self.location_changes = kwargs.pop("location_changes")
        super().__init__(*args, **kwargs)

    product = models.ForeignKey(
        "Product",
        on_delete=models.CASCADE,
        related_name="stock_movements",
    )
    movement_type = models.CharField(
        max_length=32,
        choices=MovementTypeChoices.choices,
    )
    quantity_delta = models.IntegerField(
        help_text="Positive values add stock, negative values remove stock",
    )
    quantity_before = models.IntegerField(editable=False, default=0)
    quantity_after = models.IntegerField(editable=False)
    performed_at = models.DateTimeField(default=timezone.now)
    source = models.CharField(
        max_length=32,
        choices=SourceChoices.choices,
        default=SourceChoices.MANUAL,
    )
    note = models.CharField(max_length=512, blank=True, default="")
    staff = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements",
    )

    objects = StockMovementManager()

    def clean(self):
        quantity_before = self.quantity_before or self.product.quantity
        quantity_after = self.quantity_after
        if not self.quantity_after and self.quantity_delta is not None:
            quantity_after = quantity_before + self.quantity_delta
        self.quantity_before = quantity_before
        self.quantity_after = quantity_after
        return super().clean()

    def get_location_adjustment_entities(self):
        """
        Docstring for _handle_location_adjustment

        :param self: Description
        :return: tuple: (to_create_inventory_locations, to_update_inventory_locations)
        1. Iterate through location_changes and prepare InventoryLocation instances
        2. If location_id is not set, assign default location
        3. Update quantities based on quantity_delta
        4. Separate instances into to_create and to_update lists
        5. Return the two lists
        """

        to_create_inventory_locations = []
        to_update_inventory_locations = []
        to_delete_inventory_locations = []

        location_changes = self.location_changes
        existing_locations = {
            inventory_location.location_id: inventory_location
            for inventory_location in InventoryLocation.objects.filter(
                product_id=self.product_id,
            )
        }
        if not location_changes:
            default_location = InventoryLocation(
                product_id=self.product_id,
                location=Location.get_default_location(),
                quantity_delta=self.quantity_delta,
            )
            location_changes = [default_location]

        for new_location_change in location_changes:
            if new_location_change.location_id in existing_locations:
                _inventory_location = existing_locations[
                    new_location_change.location_id
                ]
                _inventory_location.quantity += new_location_change.quantity_delta
                _inventory_location.shopify_integration = (
                    new_location_change.shopify_integration
                )
                if _inventory_location.quantity < 0:
                    raise ValidationError(
                        f"Insufficient inventory at location {new_location_change.location.name} "
                        f"for product {self.product.name}."
                    )
                if _inventory_location.pk:
                    to_update_inventory_locations.append(
                        existing_locations.pop(new_location_change.location_id)
                    )
                elif not _inventory_location.pk:
                    to_create_inventory_locations.append(
                        existing_locations.pop(new_location_change.location_id)
                    )
            else:
                quantity_delta = new_location_change.quantity_delta or 0
                if quantity_delta < 0:
                    raise ValidationError(
                        f"Insufficient inventory at location "
                        f"{new_location_change.location.name} "
                        f"for product {self.product.name}."
                    )
                to_create_inventory_locations.append(
                    InventoryLocation(
                        product_id=self.product_id,
                        location_id=new_location_change.location_id,
                        quantity=quantity_delta,
                        shopify_integration=new_location_change.shopify_integration,
                    )
                )
        to_delete_inventory_locations = existing_locations.values()
        return (
            to_create_inventory_locations,
            to_update_inventory_locations,
            to_delete_inventory_locations,
        )

    class Meta:
        ordering = ["-performed_at", "-id"]

    @transaction.atomic
    def save(
        self,
        update_product=True,  # if true, this will update product quantity
        update_shopify_locations=True,
        *args,
        **kwargs,
    ):
        instance = super().save(*args, **kwargs)
        (
            to_create_inventory_locations,
            to_update_inventory_locations,
            to_delete_inventory_locations,
        ) = self.get_location_adjustment_entities()

        shopify_store_code = getattr(self.product.client, "shopify_store_code", "")

        if to_create_inventory_locations:
            InventoryLocation.objects.bulk_create(
                objs=to_create_inventory_locations,
                shopify_store_code=shopify_store_code,
                update_shopify=update_shopify_locations,
            )
        if to_update_inventory_locations:
            InventoryLocation.objects.bulk_update(
                objs=to_update_inventory_locations,
                fields=["quantity", "shopify_integration"],
                shopify_store_code=shopify_store_code,
                update_shopify=update_shopify_locations,
            )
        if to_delete_inventory_locations:
            InventoryLocation.objects.bulk_delete(
                objs=to_delete_inventory_locations,
                shopify_store_code=shopify_store_code,
                update_shopify=update_shopify_locations,
            )
        if update_product:
            product = Product._base_manager.select_for_update().get(pk=self.product_id)
            product.save(update_fields=["updated_at", "shopify_integration"])
        return instance


class FinishedProduct(Product):
    objects = FinishedProductManager()

    class Meta:
        proxy = True
