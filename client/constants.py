from django.db import models


class OrderStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    CONFIRMED = "confirmed", "Confirmed"
    IN_PROGRESS = "in_progress", "In-Progress"
    IN_DELIVERY = "in_delivery", "In Delivery"
    DELIVERED = "delivered", "Delivered"
    BILLED = "billed", "Billed"
    PAID = "paid", "Paid"
