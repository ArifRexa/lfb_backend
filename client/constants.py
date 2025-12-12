from django.db import models


class OrderStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    # NEED_REVIEW = "need_review", "Need Review"
    CONFIRMED = "confirmed", "Confirmed"
    IN_PROGRESS = "in_progress", "In-Progress"
    DELIVERED = "delivered", "Delivered"
