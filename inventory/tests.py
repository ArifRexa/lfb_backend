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
