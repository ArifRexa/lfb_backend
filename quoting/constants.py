from django.db import models


class QuoteStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    PENDING_REVIEW = "pending_review", "Pending Review"
    SENDING = "sending", "Sending"
    SENT = "sent", "Sent to Client"
    FAILED = "failed", "Send Failed"
    REVISION_REQUESTED = "revision_requested", "Revision Requested"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    EXPIRED = "expired", "Expired"
    CONVERTED = "converted", "Converted to Order"


class MarginTypeChoices(models.TextChoices):
    FIXED_MARGIN = "fixed_margin", "Fixed $ Per Unit"
    PERCENT_MARGIN = "percent_margin", "Percentage Margin"
    FIXED_PRICE = "fixed_price", "Fixed Unit Price"
    PRICE_RANGE = "price_range", "Price Range (Manual)"


class CostComponentChoices(models.TextChoices):
    BLANK_COST = "blank_cost", "Blank / Garment Cost"
    PRINT_COST = "print_cost", "Print / Screen Cost"
    TAGGING_COST = "tagging_cost", "Tagging / Labeling Cost"
    DECORATION_COST = "decoration_cost", "Decoration Cost (Embroidery, DTG)"
    ITEM_COST = "item_cost", "Total Item Cost (Giveaways, Misc)"


class ProposalStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENDING = "sending", "Sending"
    SENT = "sent", "Sent"
    FAILED = "failed", "Send Failed"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    REVISION = "revision", "Revision Requested"
    EXPIRED = "expired", "Expired"
    CONVERTED = "converted", "Converted to Order"


class ProposalTemplateType(models.TextChoices):
    MERCHANDISE = "merchandise", "Merchandise / Production"
    SERVICE = "service", "Service / Creative"
    MIXED = "mixed", "Mixed (Merchandise + Service)"


class ConversionInterviewStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    COMPLETED = "completed", "Completed"


# These are the emails that will be cc'd on the proposal when it is sent with a quote.
PROPOSAL_WITH_QUOTE_CC_EMAILS = (
    "jana@wearelfb.com",
    "andy@wearelfb.com",
    "jacqueline@wearelfb.com",
)
# These are the emails that will be cc'd on the proposal when it is sent without a quote.
PROPOSAL_WITHOUT_QUOTE_CC_EMAILS = (
    "michael@wearelfb.com",
    "andy@wearelfb.com",
    "jacqueline@wearelfb.com",
)
