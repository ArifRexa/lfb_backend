from types import SimpleNamespace

from django.test import SimpleTestCase
from rest_framework import serializers

from client.serializers.order import OrderItemSerializer


class MinimumOrderQuantityTests(SimpleTestCase):
    def setUp(self):
        self.product = SimpleNamespace(
            name="Nashville Tee", minimum_order_quantity=24
        )

    def test_customer_order_item_below_moq_has_product_specific_message(self):
        serializer = OrderItemSerializer()

        with self.assertRaisesMessage(
            serializers.ValidationError,
            "Minimum order for Nashville Tee is 24 units. Adjust quantity to 24 or more.",
        ):
            serializer.validate({"product": self.product, "quantity": 12})

    def test_customer_order_item_at_moq_is_valid(self):
        attrs = {"product": self.product, "quantity": 24}
        self.assertEqual(OrderItemSerializer().validate(attrs), attrs)

    def test_restock_suggestion_is_raised_to_moq(self):
        self.assertEqual(
            OrderItemSerializer.quantity_at_or_above_moq(self.product, 12), 24
        )

    def test_zero_sales_does_not_create_a_restock_suggestion(self):
        self.assertEqual(
            OrderItemSerializer.quantity_at_or_above_moq(self.product, 0), 0
        )
