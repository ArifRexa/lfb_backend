"""
Pydantic schemas for Purchase Order API responses.
"""

from .invoice_matching import (
    LocationInfo,
    ClientOrderInfo,
    MatchedItemForForm,
    MatchedVendorService,
    MatchingSummary,
    ConfirmReceiptItem,
    ConfirmReceiptRequest,
    UpdatedOrderItem,
    ConfirmReceiptResponse,
    InvoiceItemMatch,
    InvoiceServiceMatch,
    InvoiceMetadata,
)

__all__ = [
    # Old schemas (still used internally by service methods)
    "LocationInfo",
    "ClientOrderInfo",
    "MatchedItemForForm",
    "MatchedVendorService",
    "MatchingSummary",
    # Receipt confirmation schemas
    "ConfirmReceiptItem",
    "ConfirmReceiptRequest",
    "UpdatedOrderItem",
    "ConfirmReceiptResponse",
    # New invoice matching schemas (used in API responses)
    "InvoiceItemMatch",
    "InvoiceServiceMatch",
    "InvoiceMetadata",
]
