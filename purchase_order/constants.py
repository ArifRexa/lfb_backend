from django.db.models import TextChoices


class VendorTypeChoices(TextChoices):
    SERVICE = "service", "Service"
    PRODUCT = "product", "Product"
    OTHER = "other", "Other"


class OrderStatusChoices(TextChoices):
    PENDING = "pending", "Pending"
    SENT = "sent", "Sent"
    PLACED = "placed", "Placed"
    ACCEPTED = "accepted", "Accepted"
    IN_TRANSIT = "in_transit", "In Transit"
    OUT_FOR_DELIVERY = "out_for_delivery", "Out for Delivery"
    DELIVERED = "delivered", "Delivered"
    RETURNED = "returned", "Returned"
