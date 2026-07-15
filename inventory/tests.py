from unittest import mock

from django.core.exceptions import ValidationError
from django.test import TestCase

from inventory.integration.shopify import (
    ShopifyInventoryLocation,
    ShopifyProduct,
    ShopifyVariant,
    _sync_inventory_locations,
    sync_product_with_variants,
)
from inventory.models import InventoryLocation, Product, StockMovement, Location
from inventory.serializers import ProductSerializer
from user.constants import UserRoleChoices
from user.models import ClientUser, User


class ProductSerializerVariantUpsertTests(TestCase):
    def setUp(self):
        self.client_user = ClientUser.objects.create(
            username="variant-client@example.com",
            email="variant-client@example.com",
            name="Variant Client",
            role=UserRoleChoices.CLIENT,
            password="test-pass",
        )
        self.parent = Product.objects.create(
            client=self.client_user,
            name="Parent",
        )
        self.location = Location.objects.create(name="Variant Warehouse")

    def stock_movement(self, quantity):
        return {
            "movement_type": StockMovement.MovementTypeChoices.SHIPMENT,
            "quantity_delta": quantity,
            "location_changes": [
                {
                    "location": self.location,
                    "quantity_delta": quantity,
                }
            ],
        }

    def test_update_upserts_variants_and_deletes_omitted_variants(self):
        retained_variant = Product.objects.create(
            parent=self.parent,
            client=self.client_user,
            name="Retained",
        )
        removed_variant = Product.objects.create(
            parent=self.parent,
            client=self.client_user,
            name="Removed",
        )

        ProductSerializer().update(
            self.parent,
            {
                "variants": [
                    {
                        "id": retained_variant.id,
                        "name": "Updated",
                        "stock_movement": self.stock_movement(3),
                    },
                    {
                        "name": "Created",
                        "stock_movement": self.stock_movement(2),
                    },
                ]
            },
        )

        variants = self.parent.variants.order_by("name")
        self.assertEqual(
            list(variants.values_list("name", flat=True)),
            ["Created", "Updated"],
        )
        self.assertFalse(Product.objects.filter(id=removed_variant.id).exists())
        self.assertEqual(
            InventoryLocation.objects.get(product=retained_variant).quantity,
            3,
        )
        self.assertEqual(
            InventoryLocation.objects.get(product=variants.get(name="Created")).quantity,
            2,
        )

    def test_update_without_variants_leaves_existing_variants_unchanged(self):
        variant = Product.objects.create(
            parent=self.parent,
            client=self.client_user,
            name="Existing",
        )

        ProductSerializer().update(self.parent, {"name": "Renamed Parent"})

        self.assertTrue(Product.objects.filter(id=variant.id).exists())

    def test_update_with_empty_variants_deletes_all_variants(self):
        Product.objects.create(
            parent=self.parent,
            client=self.client_user,
            name="Existing",
        )

        ProductSerializer().update(self.parent, {"variants": []})

        self.assertFalse(self.parent.variants.exists())


class StockMovementModelTests(TestCase):
    def setUp(self):
        self.client_user = ClientUser.objects.create(
            username="client@example.com",
            email="client@example.com",
            name="Client",
            role=UserRoleChoices.CLIENT,
            password="test-pass",
        )
        self.staff_user = User.objects.create(
            username="staff@example.com",
            email="staff@example.com",
            name="Staff",
            role=UserRoleChoices.PRODUCTION_LEAD,
            password="test-pass",
        )
        self.product = Product.objects.create(
            client=self.client_user,
            name="Sample",
            quantity=100,
        )

    def test_stock_movement_updates_product_quantity(self):
        movement = StockMovement.objects.create(
            product=self.product,
            movement_type=StockMovement.MovementTypeChoices.SHIPMENT,
            quantity_delta=-20,
            source=StockMovement.SourceChoices.MANUAL,
            staff=self.staff_user,
        )

        self.product.refresh_from_db()
        self.assertEqual(self.product.quantity, 80)
        self.assertEqual(movement.quantity_before, 100)
        self.assertEqual(movement.quantity_after, 80)

    def test_stock_movement_prevents_negative_inventory(self):
        with self.assertRaises(ValidationError):
            StockMovement.objects.create(
                product=self.product,
                movement_type=StockMovement.MovementTypeChoices.PICKUP,
                quantity_delta=-500,
            )


class ProductShopifySyncTests(TestCase):
    def setUp(self):
        self.client_user = ClientUser.objects.create(
            username="client-sync@example.com",
            email="client-sync@example.com",
            name="Sync Client",
            role=UserRoleChoices.CLIENT,
            password="test-pass",
            is_shopify_inventory=True,
            shopify_store_code="sync-store",
        )
        self.product = Product.objects.create(
            client=self.client_user,
            name="Existing",
            quantity=10,
        )

    @mock.patch("inventory.models.sync_product_with_variants")
    @mock.patch("inventory.models.iter_products")
    @mock.patch("inventory.models.ensure_inventory_webhook")
    def test_sync_shopify_inventory_for_client(self, mock_ensure, mock_iter, mock_sync):
        mock_iter.return_value = [object(), object()]
        mock_sync.side_effect = [
            (self.product, [self.product]),
            (self.product, []),
        ]

        result = Product.sync_shopify_inventory_for_client(
            self.client_user,
            register_webhook=True,
            callback_url="https://example.com/webhook",
            access_token="token",
        )

        mock_ensure.assert_called_once_with(
            "sync-store", "token", callback_url="https://example.com/webhook"
        )
        self.assertEqual(mock_sync.call_count, 2)
        for call in mock_sync.call_args_list:
            self.assertEqual(call.kwargs["client"], self.client_user)

        self.assertEqual(result["products_synced"], 2)
        self.assertEqual(result["variants_synced"], 1)

    def test_sync_requires_shopify_client(self):
        invalid_client = ClientUser.objects.create(
            username="nosync@example.com",
            email="nosync@example.com",
            name="No Sync",
            role=UserRoleChoices.CLIENT,
            password="test-pass",
            is_shopify_inventory=False,
        )

        with self.assertRaises(ValidationError):
            Product.sync_shopify_inventory_for_client(invalid_client)

    def test_variant_sync_tracks_inventory_item_id(self):
        shopify_product = ShopifyProduct(
            shopify_object_id="gid://shopify/Product/1",
            name="Parent",
            quantity=0,
            category="Cat",
            variants=[
                ShopifyVariant(
                    shopify_object_id="gid://shopify/ProductVariant/1",
                    name="Var 1",
                    sku="SKU-1",
                    quantity=1,
                    price=None,
                    inventory_item_id="gid://shopify/InventoryItem/123",
                    inventory_locations=[],
                )
            ],
        )

        _, variants = sync_product_with_variants(
            shopify_product,
            "sync-store",
            client=self.client_user,
        )

        integration = variants[0].shopify_integration
        self.assertEqual(integration["inventory_item_id"], "gid://shopify/InventoryItem/123")
        self.assertIn("last_sync_at", integration)

    def test_inventory_location_sync_saves_shopify_metadata(self):
        location_payload = ShopifyInventoryLocation(
            shopify_object_id="gid://shopify/Location/1",
            location="Warehouse A",
            quantity=5,
        )

        _sync_inventory_locations(
            self.product,
            [location_payload],
            store_code=self.client_user.shopify_store_code,
        )

        default_location = Location.get_default_location()
        inv_location = InventoryLocation.objects.get(
            product=self.product,
            shopify_integration__isnull=False,
        )
        integration = inv_location.shopify_integration
        self.assertIsInstance(integration, list)
        self.assertEqual(len(integration), 1)
        integration = integration[0]
        self.assertEqual(inv_location.location, default_location)
        self.assertEqual(inv_location.quantity, 5)
        self.assertEqual(integration["id"], "gid://shopify/Location/1")
        self.assertEqual(integration["location_name"], "Warehouse A")
        self.assertEqual(integration["store_code"], self.client_user.shopify_store_code)
        self.assertEqual(integration["quantity"], 5)
        self.assertIn("last_sync_at", integration)

    def test_inventory_location_sync_updates_existing_records(self):
        default_location = Location.get_default_location()
        existing = InventoryLocation.objects.create(
            product=self.product,
            location=default_location,
            quantity=2,
        )
        location_payload = ShopifyInventoryLocation(
            shopify_object_id="gid://shopify/Location/2",
            location="Warehouse B",
            quantity=9,
        )

        _sync_inventory_locations(
            self.product,
            [location_payload],
            store_code=self.client_user.shopify_store_code,
        )

        existing.refresh_from_db()
        integration = existing.shopify_integration
        self.assertIsInstance(integration, list)
        self.assertEqual(len(integration), 1)
        integration = integration[0]
        self.assertEqual(existing.location, default_location)
        self.assertEqual(existing.quantity, 9)
        self.assertEqual(integration["id"], "gid://shopify/Location/2")
        self.assertEqual(integration["location_name"], "Warehouse B")
        self.assertEqual(integration["store_code"], self.client_user.shopify_store_code)
        self.assertEqual(integration["quantity"], 9)
        self.assertIn("last_sync_at", integration)
