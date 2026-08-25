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
    DELIVERED = (
        "delivered",
        "Delivered",
    )  # PO received at warehouse. Create task to process the PO.
    PROCESSED = "processed", "Processed"  # PO processed at warehouse.
    RETURNED = "returned", "Returned"

    CANCELED = "canceled", "Canceled"


class VendorOverrideReasonChoices(TextChoices):
    BETTER_QUALITY = "better_quality", "Better Quality"
    FASTER_LEAD_TIME = "faster_lead_time", "Faster Lead Time"
    EXISTING_RELATIONSHIP = "existing_relationship", "Existing Relationship"
    PRICE_BREAK = "price_break", "Price Break"
    CLIENT_SPECIFIED = "client_specified", "Client Specified"
    OTHER = "other", "Other"