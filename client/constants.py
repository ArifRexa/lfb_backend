from django.db import models


class OrderStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    CONFIRMED = "confirmed", "Confirmed"
    IN_PROGRESS = "in_progress", "In-Progress"
    IN_DELIVERY = "in_delivery", "In Delivery"
    INCOMPLETE = "incomplete", "Incomplete"  # partial delivery
    PO_RECEIVED = "po_received", "PO Received at Warehouse"
    DELIVERED = "delivered", "Delivered"
    BILLED = "billed", "Billed"
    PAID = "paid", "Paid"
    CANCELLED = "cancelled", "Cancelled"


class ShipmentStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    PLACED = "placed", "Placed"
    ACCEPTED = (
        "accepted",
        "Accepted",
    )  # shipment is accepted by the shipping company/shipstation (equivalent to Shipped)
    IN_TRANSIT = "in_transit", "In Transit"
    OUT_FOR_DELIVERY = "out_for_delivery", "Out for Delivery"
    DELIVERED = "delivered", "Delivered"
    RETURNED = "returned", "Returned"
    CANCELED = "canceled", "Canceled"


class ClientBillingTypeChoices(models.TextChoices):
    RETAINER = "retainer", "Retainer"
    ADHOC = "adhoc", "Ad-hoc"
    PROPOSAL = "proposal", "Proposal"


RESTOCK_LINK_MAX_AGE_SECONDS = 60 * 60 * 24 * 7


class RestockSuggestionStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    EMAIL_SENT = "email_sent", "Email Sent"
    REVIEW = "review", "Review Requested"
    CLIENT_APPROVED = "client_approved", "Approved by Client"
    APPROVED = "approved", "Approved by LFB"
    REJECTED = "rejected", "Rejected"


class RestockRejectReasonChoices(models.TextChoices):
    OUT_OF_STOCK = "out_of_stock", "Out of stock"
    CLIENT_REJECTED = "client_rejected", "Rejected by client"
    OVERSTOCK = "overstock", "Overstock"
    DISCONTINUED = "discontinued", "Discontinued"
    NOT_IN_SCOUT = "not_in_scout", "Not in Scout"
    LFB_REJECTED = "lfb_rejected", "Rejected by LFB"


class ClientRevenueTypeChoices(models.TextChoices):
    """How a client's invoice value is treated in profitability reporting."""

    CASH = "cash", "Cash"
    PRO_BONO = "pro_bono", "Pro Bono"
    BARTER = "barter", "Barter"
