from unittest import mock

from django.core.exceptions import ValidationError
from django.test import TestCase

from inventory.models import Product, StockMovement
from user.constants import UserRoleChoices
from user.models import ClientUser, User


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
            "sync-store", "token", "https://example.com/webhook"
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
