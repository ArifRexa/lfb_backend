from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from purchase_order.constants import OrderStatusChoices

# SS_ACTIVEWEAR_DELIVERY_STATUS_MAP: dict[str, str] = {
#     "Picked Up": OrderStatusChoices.ACCEPTED,
#     "Shipped": OrderStatusChoices.IN_TRANSIT,
#     "Shipped - Delivered": OrderStatusChoices.DELIVERED,
#     "Shipped - Exception": OrderStatusChoices.IN_TRANSIT,
#     "Shipped - Expired": OrderStatusChoices.RETURNED,
#     "Shipped - In Transit": OrderStatusChoices.IN_TRANSIT,
#     "Shipped - Out For Delivery": OrderStatusChoices.OUT_FOR_DELIVERY,
#     "Shipped - Pending": OrderStatusChoices.PLACED,
#     "Shipped - Unknown": OrderStatusChoices.PLACED,
# }

SS_ACTIVEWEAR_ORDER_STATUS_MAP: dict[str, str] = {
    "In Progress": OrderStatusChoices.PLACED,
    "InProgress": OrderStatusChoices.PLACED,
    "Shipped": OrderStatusChoices.IN_TRANSIT,
    "Completed": OrderStatusChoices.DELIVERED,
    "Canceled": OrderStatusChoices.CANCELED,
    "Cancelled": OrderStatusChoices.CANCELED,
}


# def map_ssactivewear_delivery_status(
#     delivery_status: str | None,
# ) -> str | None:
#     if not delivery_status:
#         return None
#     return SS_ACTIVEWEAR_DELIVERY_STATUS_MAP.get(delivery_status.strip())


def map_ssactivewear_order_status(
    order_status: str | None,
) -> str | None:
    if not order_status:
        return None
    return SS_ACTIVEWEAR_ORDER_STATUS_MAP.get(order_status.strip())


class SSActivewearShippingAddress(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    customer: str | None = None
    attn: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    zip: str | None = None


class SSActiveWearOrder(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    guid: str | None = None
    company_name: str | None = Field(default=None, alias="companyName")
    warehouse_abbr: str | None = Field(default=None, alias="warehouseAbbr")
    order_number: str | None = Field(default=None, alias="orderNumber")
    invoice_number: str | None = Field(default=None, alias="invoiceNumber")
    po_number: str | None = Field(default=None, alias="poNumber")
    customer_number: str | None = Field(default=None, alias="customerNumber")
    order_date: datetime | None = Field(default=None, alias="orderDate")
    ship_date: datetime | None = Field(default=None, alias="shipDate")
    expected_delivery_date: datetime | None = Field(
        default=None, alias="expectedDeliveryDate"
    )
    actual_delivery_date: datetime | None = Field(
        default=None, alias="actualDeliveryDate"
    )
    quoted_delivery_date: datetime | None = Field(
        default=None, alias="quotedDeliveryDate"
    )
    invoice_date: datetime | None = Field(default=None, alias="invoiceDate")
    order_type: str | None = Field(default=None, alias="orderType")
    terms: str | None = None
    order_status: str | None = Field(default=None, alias="orderStatus")
    dropship: bool | None = None
    shipping_carrier: str | None = Field(default=None, alias="shippingCarrier")
    shipping_method: str | None = Field(default=None, alias="shippingMethod")
    ship_blind: bool | None = Field(default=None, alias="shipBlind")
    shipping_collect_number: str | None = Field(
        default=None, alias="shippingCollectNumber"
    )
    tracking_number: str | None = Field(default=None, alias="trackingNumber")
    shipping_address: SSActivewearShippingAddress | None = Field(
        default=None, alias="shippingAddress"
    )
    subtotal: float | None = None
    shipping: float | None = None
    shipping_saved: float | None = Field(default=None, alias="shippingSaved")
    cod: float | None = None
    tax: float | None = None
    small_order_fee: float | None = Field(default=None, alias="smallOrderFee")
    cupon_discount: float | None = Field(default=None, alias="cuponDiscount")
    sample_discount: float | None = Field(default=None, alias="sampleDiscount")
    set_up_fee: float | None = Field(default=None, alias="setUpFee")
    restock_fee: float | None = Field(default=None, alias="restockFee")
    debit_credit: float | None = Field(default=None, alias="debitCredit")
    total: float | None = None
    total_pieces: int | None = Field(default=None, alias="totalPieces")
    total_lines: int | None = Field(default=None, alias="totalLines")
    total_weight: float | None = Field(default=None, alias="totalWeight")
    total_boxes: int | None = Field(default=None, alias="totalBoxes")
    delivery_status: str | None = Field(default=None, alias="deliveryStatus")
    conveyor_lane: str | None = Field(default=None, alias="conveyorLane")

    @property
    def mapped_po_status(self) -> str | None:
        return map_ssactivewear_order_status(self.order_status)


class SSActivewearTrackingCheckpoint(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    checkpoint_date: str | None = Field(default=None, alias="checkpointDate")
    checkpoint_time: str | None = Field(default=None, alias="checkpointTime")
    checkpoint_location: str | None = Field(default=None, alias="checkpointLocation")
    checkpoint_status_message: str | None = Field(
        default=None, alias="checkpointStatusMessage"
    )


class SSActivewearTrackingRecord(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    carrier_name: str | None = Field(default=None, alias="carrierName")
    tracking_number: str | None = Field(default=None, alias="trackingNumber")
    origin: str | None = None
    expected_delivery_date_time: datetime | None = Field(
        default=None, alias="expectedDeliveryDateTime"
    )
    actual_delivery_date_time: datetime | None = Field(
        default=None, alias="actualDeliveryDateTime"
    )
    service_type: str | None = Field(default=None, alias="serviceType")
    signed_by: str | None = Field(default=None, alias="signedBy")
    latest_checkpoint: SSActivewearTrackingCheckpoint | None = Field(
        default=None, alias="latestCheckpoint"
    )
    order_number: str | None = Field(default=None, alias="orderNumber")
    invoice_number: str | None = Field(default=None, alias="invoiceNumber")


def parse_ssactivewear_order_response(data: Any) -> list[SSActiveWearOrder]:
    if isinstance(data, dict):
        return [SSActiveWearOrder.model_validate(data)]
    if not isinstance(data, list):
        return []

    return [
        SSActiveWearOrder.model_validate(item)
        for item in data
        if isinstance(item, dict)
    ]


def parse_ssactivewear_tracking_response(
    data: Any,
) -> list[SSActivewearTrackingRecord]:
    if not isinstance(data, list):
        return []

    records: list[SSActivewearTrackingRecord] = []
    for group in data:
        if isinstance(group, list):
            for item in group:
                if isinstance(item, dict):
                    records.append(SSActivewearTrackingRecord.model_validate(item))
        elif isinstance(group, dict):
            records.append(SSActivewearTrackingRecord.model_validate(group))
    return records
