import json
import logging
import os
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx
import requests
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.dateparse import parse_date, parse_datetime
from environs import Env
from pydantic import BaseModel, ConfigDict, Field, computed_field
from pydantic import ValidationError as PydanticValidationError

from app.settings import APP_URL
from app.utils import as_money
from client.constants import ShipmentStatusChoices
from client.models import Order as COrder
from client.models import OrderItem, Shipment, ShipmentItem
from client.schemas import (
    CustomItemSchema,
    EndCustomerAddressSchema,
    PackageListSchema,
    PackageSchema,
)
from client.utils import get_product_name
from inventory.constants import VariantTypeChoices
from inventory.models import FinishedProduct, Product
from user.models import Address

env = Env()

logger = logging.getLogger(__name__)


SHIPSTATION_API_URL_V1 = "https://ssapi.shipstation.com"
SHIPSTATION_API_URL_V2 = "https://api.shipstation.com"

v1_api_key = env.str("SHIPSTATION_V1_API_KEY", "")
v1_api_secret = env.str("SHIPSTATION_V1_API_SECRET", "")

v2_api_key = env.str("SHIPSTATION_V2_API_KEY", "")


_DEFAULT_US_STATE = "TN"
_LFB_ADDRESS = {
    "default_name": "LOADED FOR BEAR",
    "default_email": "billing@wearelfb.com",
}
_ADDRESS_KEYS = ("ship_to", "ship_from", "return_to")


SHIPSTATION_TRACKING_STATUS_MAPPING = {
    "Accepted": ShipmentStatusChoices.ACCEPTED,
    "In Transit": ShipmentStatusChoices.IN_TRANSIT,
    "Delivered": ShipmentStatusChoices.DELIVERED,
    "Exception": ShipmentStatusChoices.PENDING,
    "Unknown": ShipmentStatusChoices.PENDING,
    "Not Yet In System": ShipmentStatusChoices.PENDING,
    "Delivered To The Collection Location": ShipmentStatusChoices.DELIVERED,
}

# detailed status mapping from https://docs.shipstation.com/apis/openapi/labels/get_tracking_log_from_label
SHIPSTATION_TRACKING_DETAIL_STATUS_MAPPING = {
    "AWAITING_ELECTRONIC_ADVICE": ShipmentStatusChoices.PENDING,
    "AWAITING_DESPATCH": ShipmentStatusChoices.ACCEPTED,
    "COLLECTION_REQUESTED": ShipmentStatusChoices.ACCEPTED,
    "COLLECTION_FAILED": ShipmentStatusChoices.ACCEPTED,
    "ELEC_ADVICE_RECD_BY_CARRIER": ShipmentStatusChoices.ACCEPTED,
    "NOT_YET_RECEIVED_BY_CARRIER": ShipmentStatusChoices.ACCEPTED,
    "COLLECTION_MADE": ShipmentStatusChoices.IN_TRANSIT,
    "DESPATCHED": ShipmentStatusChoices.IN_TRANSIT,
    "RECEIVED_BY_CARRIER": ShipmentStatusChoices.IN_TRANSIT,
    "RECD_BY_CARRIER_NO_ELEC_ADVICE": ShipmentStatusChoices.IN_TRANSIT,
    "IN_TRANSIT": ShipmentStatusChoices.IN_TRANSIT,
    "HUB_SCAN_OUT": ShipmentStatusChoices.IN_TRANSIT,
    "RECEIVED_LOCAL_DELIVERY_DEPOT": ShipmentStatusChoices.IN_TRANSIT,
    "SUB_CONTRACTOR_EVENT": ShipmentStatusChoices.IN_TRANSIT,
    "SUB_CONTRACTOR_RECEIVED": ShipmentStatusChoices.IN_TRANSIT,
    "MISSORTED": ShipmentStatusChoices.IN_TRANSIT,
    "ROUTING_ERROR": ShipmentStatusChoices.IN_TRANSIT,
    "CARRIER_DELAYS": ShipmentStatusChoices.IN_TRANSIT,
    "DELAYED_NOT_CARRIER": ShipmentStatusChoices.IN_TRANSIT,
    "CUSTOMS_CLEARED": ShipmentStatusChoices.IN_TRANSIT,
    "CUSTOMS_PROCESSING": ShipmentStatusChoices.IN_TRANSIT,
    "HELD_BY_CARRIER": ShipmentStatusChoices.IN_TRANSIT,
    "HELD_BY_CARRIER_FOR_CLEARANCE_PRE_PROCESSING": ShipmentStatusChoices.IN_TRANSIT,
    "HELD_BY_CUSTOMS": ShipmentStatusChoices.IN_TRANSIT,
    "HELD_BY_EXPORT_CUSTOMS": ShipmentStatusChoices.IN_TRANSIT,
    "HELD_BY_IMPORT_CUSTOMS": ShipmentStatusChoices.IN_TRANSIT,
    "ADDRESS_QUERY": ShipmentStatusChoices.IN_TRANSIT,
    "INCORRECT_DECLARATION": ShipmentStatusChoices.IN_TRANSIT,
    "INFORMATION": ShipmentStatusChoices.IN_TRANSIT,
    "PARCEL_OVER_LABELLED": ShipmentStatusChoices.IN_TRANSIT,
    "PARCEL_REPACKED": ShipmentStatusChoices.IN_TRANSIT,
    "PARCEL_UPDATE_NOTIFICATION_VIA_EMAIL": ShipmentStatusChoices.IN_TRANSIT,
    "PARCEL_UPDATE_NOTIFICATION_VIA_SMS": ShipmentStatusChoices.IN_TRANSIT,
    "POST_TRANSIT_STATUS": ShipmentStatusChoices.IN_TRANSIT,
    "OUT_FOR_DELIVERY": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "DELIVERY_ARRANGED_WITH_RECIPIENT": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "ATTEMPTED_DELIVERY": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "ATTEMPTED_DELIVERY_2ND": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "ATTEMPTED_DELIVERY_3RD": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "CUSTOMER_CARDED": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "CUSTOMER_IDENTIFICATION_FAILED": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "NO_ACCESS_TO_RECIPIENTS_ADDRESS": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "COD_AMOUNT_NOT_PAID": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "INVALID_METHOD_OF_PAYMENT": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "AWAITING_COLLECTION_FROM_PICKUP_POINT": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "COLLECT_AT_LOCAL_PO": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "CUSTOMER_TO_COLLECT_FROM_CARRIER": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "DELIVERED": ShipmentStatusChoices.DELIVERED,
    "DELIVERED_DAMAGED": ShipmentStatusChoices.DELIVERED,
    "DELIVERED_IN_PART": ShipmentStatusChoices.DELIVERED,
    "DELIVERED_SPECIFIED_SAFE_PLACE": ShipmentStatusChoices.DELIVERED,
    "DELIVERED_TO_ALTERNATIVE_DELIVERY_LOCATION": ShipmentStatusChoices.DELIVERED,
    "DELIVERED_TO_NEIGHBOUR": ShipmentStatusChoices.DELIVERED,
    "DELIVERED_TO_PO_BOX": ShipmentStatusChoices.DELIVERED,
    "DELIVERED_TO_LOCKER_COLLECTION_POINT": ShipmentStatusChoices.DELIVERED,
    "PARCEL_COLLECTED_FROM_PICKUP_POINT": ShipmentStatusChoices.DELIVERED,
    "COD_AMOUNT_PAID": ShipmentStatusChoices.DELIVERED,
    "PROOF_OF_DELIVERY": ShipmentStatusChoices.DELIVERED,
    "CUSTOMER_MOVED": ShipmentStatusChoices.RETURNED,
    "HAZARDOUS_PROHIBITED": ShipmentStatusChoices.RETURNED,
    "NOT_COLLECTED_FROM_PICKUP_POINT": ShipmentStatusChoices.RETURNED,
    "NOT_DELIVERED": ShipmentStatusChoices.RETURNED,
    "NOT_DELIVERED_ADDRESSEE_DECEASED": ShipmentStatusChoices.RETURNED,
    "PARCEL_DAMAGED": ShipmentStatusChoices.RETURNED,
    "PARCEL_DISPOSED": ShipmentStatusChoices.RETURNED,
    "PARCEL_LOST": ShipmentStatusChoices.RETURNED,
    "PARCEL_OUTSIDE_OF_SERVICE_CAPABILITY": ShipmentStatusChoices.RETURNED,
    "REFUSED_BY_CUSTOMER": ShipmentStatusChoices.RETURNED,
    "RETURN_TO_SENDER": ShipmentStatusChoices.RETURNED,
    "CANCELLED": ShipmentStatusChoices.CANCELED,
    "CANCELLED_BEFORE_DESPATCH": ShipmentStatusChoices.CANCELED,
}

_SHIPMENT_STATUS_MAP = {
    "pending": "pending",
    "processing": "processing",
    "shipped": "label_purchased",
    "in_transit": "label_purchased",
    "delivered": "label_purchased",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "on_hold": "pending",
    "ready_to_ship": "processing",
}

_SS_INBOUND_STATUS_MAP = {
    "pending": ShipmentStatusChoices.PENDING,
    "processing": ShipmentStatusChoices.PLACED,
    "label_purchased": ShipmentStatusChoices.PLACED,
    "in_transit": ShipmentStatusChoices.IN_TRANSIT,
    "out_for_delivery": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "delivered": ShipmentStatusChoices.DELIVERED,
    "returned": ShipmentStatusChoices.RETURNED,
}


class TShipstationAddress(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = ""
    phone: str | None = ""
    email: str | None = ""
    address_line1: str | None = ""
    address_line2: str | None = ""
    city_locality: str | None = ""
    state_province: str | None = ""
    postal_code: str | None = ""
    country_code: str | None = ""
    address_residential_indicator: str | None = "unknown"
    shipstation_address_id: str | None = ""

    def to_scout_custom_address(self) -> EndCustomerAddressSchema:
        return EndCustomerAddressSchema(
            name=self.name or "",
            phone=self.phone or "",
            email=self.email or "",
            address_line1=self.address_line1 or "",
            address_line2=self.address_line2 or "",
            city=self.city_locality or "",
            state=self.state_province or "",
            postal_code=self.postal_code or "",
            country=self.country_code or "",
            is_residential=self.address_residential_indicator == "yes",
            province_code=self.state_province or "",
            country_code=self.country_code or "",
        )


class TShipstationWeight(BaseModel):
    value: float
    unit: str


class TShipstationDimensions(BaseModel):
    unit: str = "inch"
    length: float
    width: float
    height: float


class TShipstationPackage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    package_id: str | None = None
    weight: TShipstationWeight
    dimensions: TShipstationDimensions | None = None
    tracking_number: str | None = None


class TShipstationItemOption(BaseModel):
    name: str
    value: str


class TShipstationItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    quantity: int
    sku: str
    unit_price: int | float | None = None
    shipping_amount: float | None = None
    options: list[TShipstationItemOption] | None = None
    external_order_item_id: str | None = None
    product_id: str | None = None
    image_url: str | None = None
    weight: TShipstationWeight | None = None
    sales_order_id: str | None = None


class ShipstationAmount(BaseModel):
    currency: str
    amount: float


class TShipstationData(BaseModel):
    model_config = ConfigDict(extra="ignore")

    external_shipment_id: str
    items: list[TShipstationItem] = Field(default_factory=list)
    ship_to: TShipstationAddress | None = None
    ship_from: TShipstationAddress | None = None
    return_to: TShipstationAddress | None = None
    packages: list[TShipstationPackage] | None = None
    validate_address: str | None = None
    shipment_status: str | None = None
    create_sales_order: bool | None = None
    carrier_id: str | None = None
    requested_shipment_service: str | None = None
    store_id: str | None = None
    notes_from_buyer: str | None = None
    notes_for_gift: str | None = None
    is_gift: bool | None = None
    zone: str | int | None = None
    display_scheme: str | None = None
    assigned_user: str | None = None
    order_date: str | None = None
    deliver_by_date: str | None = None
    service_code: str | None = None
    warehouse_id: str | None = None
    shipment_id: str | None = None
    shipment_number: str | None = None
    tracking_number: str | None = None
    total_weight: TShipstationWeight | None = None
    amount_paid: ShipstationAmount | None = None
    shipping_paid: ShipstationAmount | None = None
    tax_paid: ShipstationAmount | None = None

    @computed_field
    @property
    def scout_store_id(self) -> str:
        return (
            str(self.store_id).removeprefix("se-")
            if str(self.store_id).startswith("se-")
            else str(self.store_id)
        )

    @computed_field
    @property
    def subtotal(self) -> float:
        return sum((item.quantity or 1) * (item.unit_price or 0) for item in self.items)

    @computed_field
    @property
    def sales_order_id(self) -> str:
        for item in self.items:
            if item.sales_order_id:
                return item.sales_order_id
        return ""

    @computed_field
    @property
    def scout_status(self) -> str:
        status = (self.shipment_status or "").lower()
        if status in ShipmentStatusChoices.values:
            return status
        return _SS_INBOUND_STATUS_MAP.get(status, ShipmentStatusChoices.PENDING)

    @computed_field
    @property
    def scout_warehouse_address(self) -> int | None:
        if address := Address.objects.filter(
            shipstation_address_id=self.warehouse_id
        ).first():
            return address.pk
        return None

    @computed_field
    @property
    def scout_packages(self) -> PackageListSchema:
        return PackageListSchema.model_validate(
            [
                PackageSchema.model_validate(package.model_dump())
                for package in self.packages or []
            ]
        )

    def dump(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True, exclude={"subtotal"})


def _headers() -> dict[str, str]:
    if not v2_api_key:
        raise ValueError("SHIPSTATION_V2_API_KEY is not set")
    return {
        "Content-Type": "application/json",
        "API-Key": v2_api_key,
    }


def _invoke(
    method: str,
    path: str = "",
    payload: Any | None = None,
    params: Any | None = None,
    *,
    url: str | None = None,
) -> Any | None:
    request_url = url or f"{SHIPSTATION_API_URL_V2}{path}"
    try:
        kwargs: dict[str, Any] = {
            "headers": _headers(),
            "timeout": 30,
        }
        if payload is not None:
            kwargs["json"] = payload
        safe_headers = {
            **kwargs["headers"],
            "API-Key": "***",
        }
        logger.info(
            "ShipStation request %s %s\nheaders=%s\nbody=%s",
            method.upper(),
            request_url,
            json.dumps(safe_headers, indent=2),
            json.dumps(payload, indent=2, default=str) if payload is not None else None,
        )
        response = requests.request(
            method.upper(),
            request_url,
            params=params,
            **kwargs,
        )
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()
    except requests.HTTPError as exc:
        response = exc.response
        body = response.text.strip() if response is not None and response.text else ""
        logger.error(
            "Failed to invoke ShipStation API %s %s: %s%s",
            method.upper(),
            request_url,
            exc,
            f" - {body}" if body else "",
        )
        return None
    except requests.RequestException as exc:
        logger.error(
            "Failed to invoke ShipStation API %s %s: %s",
            method.upper(),
            request_url,
            exc,
        )
        return None


def _format_address(address: Address | dict) -> dict[str, Any]:
    if isinstance(address, dict):
        data = dict(address)
        # data.setdefault("country_code", "US")
        if "city_locality" not in data and data.get("city"):
            data["city_locality"] = data.pop("city")
        if "state_province" not in data and data.get("state"):
            data["state_province"] = data.pop("state")
        if "country_code" not in data and data.get("country"):
            data["country_code"] = data.pop("country")
        return data

    data: dict[str, Any] = {
        "name": address.name or "",
        "phone": address.phone or "",
        "address_line1": address.address_line1,
        "city_locality": address.city,
        "state_province": address.state or _DEFAULT_US_STATE,
        "postal_code": address.postal_code,
        "country_code": "US",
    }
    if address.email:
        data["email"] = address.email
    if address.address_line2:
        data["address_line2"] = address.address_line2
    if address.is_residential is not None:
        data["address_residential_indicator"] = (
            "yes" if address.is_residential else "no"
        )
    return data


def get_shipstation_carriers() -> dict[str, Any] | None:
    return _invoke("GET", "/v2/carriers")


def validate_shipstation_address(
    address: dict[str, Any] | Address,
) -> dict[str, Any] | None:
    result = _invoke(
        "POST",
        "/v2/addresses/validate",
        _format_address(address),
    )
    return result if isinstance(result, dict) else None


def validate_shipstation_addresses(
    addresses: dict[str, Any] | list[Any],
) -> list[dict[str, Any]] | None:
    if not isinstance(addresses, list):
        addresses = [addresses]

    results: list[dict[str, Any]] = []
    for address in addresses:
        result = validate_shipstation_address(address)
        if result is None:
            return None
        results.append(result)
    return results


def _address_from_model(
    address, *, default_name: str, default_email: str = ""
) -> TShipstationAddress:
    return TShipstationAddress(
        name=address.name or default_name,
        phone=address.phone or "000-000-0000",
        email=address.email or default_email,
        address_line1=address.address_line1 or "Unknown Address",
        address_line2=address.address_line2 or "",
        city_locality=address.city or "",
        state_province=address.state or _DEFAULT_US_STATE,
        postal_code=address.postal_code or "",
        country_code="US",
        address_residential_indicator="yes" if address.is_residential else "no",
        shipstation_address_id=address.shipstation_address_id or "",
    )


def _address_summary(address: TShipstationAddress) -> str:
    parts = [
        address.address_line1,
        address.address_line2,
        address.city_locality,
        address.state_province,
        address.postal_code,
    ]
    return ", ".join(part for part in parts if part)


_ADDRESS_VALIDATION_FIELDS = {
    "ship_to": "is_valid_ship_to_address",
    "ship_from": "is_valid_ship_from_address",
    "return_to": "is_valid_return_to_address",
}


def _address_validation_result(validated: dict[str, bool]) -> dict[str, bool]:
    return {_ADDRESS_VALIDATION_FIELDS[key]: value for key, value in validated.items()}


def _apply_validated_addresses(shipment_data: TShipstationData) -> dict[str, bool]:
    entries = [
        (key, address)
        for key in _ADDRESS_KEYS
        if (address := getattr(shipment_data, key, None)) and address.address_line1
    ]
    if not entries:
        return {}

    keys, addresses = zip(*entries)
    results = validate_shipstation_addresses(
        [address.model_dump() for address in addresses]
    )
    if results is None:
        for key, address in entries:
            logger.error(
                "ShipStation address validation request failed for %s: %s",
                key,
                _address_summary(address),
            )
        return _address_validation_result(dict.fromkeys(keys, False))

    if len(results) != len(entries):
        logger.error(
            "ShipStation address validation result count mismatch for: %s",
            "; ".join(f"{key}={_address_summary(address)}" for key, address in entries),
        )
        return _address_validation_result(dict.fromkeys(keys, False))

    validated: dict[str, bool] = {}
    for (key, address), result in zip(entries, results):
        status = (result.get("status") or "").lower()
        if status not in ("verified", "warning"):
            logger.error(
                "ShipStation could not validate %s address (%s): status=%s messages=%s",
                key,
                _address_summary(address),
                result.get("status"),
                result.get("messages") or [],
            )
            validated[key] = False
            return _address_validation_result(validated)
        matched = result.get("matched_address") or {}
        known = {
            field: value
            for field, value in matched.items()
            if value and field in TShipstationAddress.model_fields
        }
        setattr(shipment_data, key, address.model_copy(update=known))
        validated[key] = True
    return _address_validation_result(validated)


def _shipstation_date(value: date | datetime | None) -> str | None:
    if not value:
        return None
    if isinstance(value, datetime):
        value = value.date()
    return f"{value.isoformat()}T00:00:00.000Z"


def _deliver_by_date_for_shipment(shipment: Shipment) -> str | None:
    deliver_by = shipment.due_date
    if not deliver_by and shipment.order_id:
        deliver_by = shipment.order.desired_delivery_date
    return _shipstation_date(deliver_by)


def _packages_payload_for_shipment(shipment: Shipment) -> list[TShipstationPackage]:
    packages: list[TShipstationPackage] = []
    for package in shipment.packages or []:
        if not isinstance(package, dict):
            continue

        weight = package.get("weight") or {}
        weight_value = weight.get("value")
        if weight_value is None:
            continue

        payload = TShipstationPackage(
            weight=TShipstationWeight(
                value=float(weight_value),
                unit="pound",
            )
        )

        dimensions = package.get("dimensions") or {}
        if all(
            dimensions.get(key) is not None for key in ("length", "width", "height")
        ):
            payload.dimensions = TShipstationDimensions(
                unit="inch",
                length=float(dimensions["length"]),
                width=float(dimensions["width"]),
                height=float(dimensions["height"]),
            )

        packages.append(payload)
    return packages


def _number_or_zero(value: Any) -> int | float:
    if value is None:
        return 0

    amount = float(value)
    return int(amount) if amount.is_integer() else amount


def _get_ship_to_address(shipment: Shipment) -> TShipstationAddress:

    if shipment.end_customer_address:
        end_customer_address = EndCustomerAddressSchema.model_validate(
            shipment.end_customer_address
        )
        return TShipstationAddress(
            name=end_customer_address.name,
            phone=end_customer_address.phone,
            email=end_customer_address.email,
            address_line1=end_customer_address.address_line1,
            address_line2=end_customer_address.address_line2,
            city_locality=end_customer_address.city,
            state_province=end_customer_address.province_code,
            postal_code=end_customer_address.postal_code,
            country_code="US",
            address_residential_indicator="yes"
            if end_customer_address.is_residential
            else "no",
        )
    elif not shipment.end_customer_address and shipment.ship_to_address:
        return _address_from_model(
            shipment.ship_to_address,
            default_name="Unknown Customer",
            default_email="unknown@example.com",
        )
    else:
        return TShipstationAddress(
            name=shipment.client.name or "Unknown Customer",
            phone=shipment.client.phone or "000-000-0000",
            email=shipment.client.email or "unknown@example.com",
            address_line1="Unknown Address",
            address_line2="",
            city_locality="",
            state_province=_DEFAULT_US_STATE,
            postal_code="",
            country_code="US",
            address_residential_indicator="unknown",
        )


def _fill_route(data: TShipstationData, shipment: Shipment) -> None:
    """
    if the ship_to address has a shipstation_address_id, then we use that as the warehouse_id
    """
    data.ship_to = _get_ship_to_address(shipment)

    if shipment.ship_from_address.shipstation_address_id:
        data.warehouse_id = shipment.ship_from_address.shipstation_address_id
    else:
        if shipment.ship_from_address:
            data.ship_from = _address_from_model(
                shipment.ship_from_address, **_LFB_ADDRESS
            )
        if shipment.return_to_address:
            data.return_to = _address_from_model(
                shipment.return_to_address, **_LFB_ADDRESS
            )
    if packages := _packages_payload_for_shipment(shipment):
        data.packages = packages


def _apply_item_ids(item_data: TShipstationItem, item, product) -> None:
    if item.client_order_item_id:
        item_data.external_order_item_id = str(item.client_order_item_id)
    if product.id:
        item_data.product_id = str(product.id)


def _update_items(shipment: Shipment) -> list[TShipstationItem]:
    items: list[TShipstationItem] = []
    for item in shipment.items.select_related(
        "product", "product__parent", "product__parent__parent"
    ):
        product = item.product
        item_data = TShipstationItem(
            name=get_product_name(product),
            quantity=item.quantity,
            sku=product.sku or "",
            unit_price=_number_or_zero(item.unit_price),
        )
        _apply_item_ids(item_data, item, product)
        if item.color:
            item_data.options = [TShipstationItemOption(name="color", value=item.color)]
        items.append(item_data)
    return items


def _create_items(shipment: Shipment) -> list[TShipstationItem]:
    items: list[TShipstationItem] = []
    for item in shipment.items.select_related("product", "product__parent"):
        product = item.product
        item_data = TShipstationItem(
            name=get_product_name(product),
            quantity=item.quantity,
            sku=product.sku or "no-sku",
        )
        if item.unit_price:
            item_data.unit_price = float(item.unit_price)
        if item.amount:
            item_data.shipping_amount = float(item.amount)

        options: list[TShipstationItemOption] = []
        if item.color:
            options.append(TShipstationItemOption(name="color", value=item.color))
        if options:
            item_data.options = options

        _apply_item_ids(item_data, item, product)
        if getattr(product, "image_url", None):
            item_data.image_url = product.image_url
        if getattr(product, "weight", None):
            item_data.weight = TShipstationWeight(
                value=float(product.weight),
                unit=getattr(product, "weight_unit", "ounce"),
            )
        items.append(item_data)

    for custom_item in shipment.custom_items:
        name = custom_item.get("name")
        item_data = TShipstationItem(
            name=name,
            quantity=custom_item.get("quantity", 0),
            sku=custom_item.get("sku", ""),
            unit_price=custom_item.get("unit_price"),
        )
        options: list[TShipstationItemOption] = []
        if color := custom_item.get("color"):
            options.append(TShipstationItemOption(name="color", value=color))
        if size := custom_item.get("size"):
            options.append(TShipstationItemOption(name="size", value=size))
        if options:
            item_data.options = options
        items.append(item_data)
    return items


def format_shipment_update_for_shipstation(shipment: Shipment) -> TShipstationData:
    data = TShipstationData(external_shipment_id=str(shipment.id))
    _fill_route(data, shipment)
    data.items = _update_items(shipment)
    return data


def format_shipment_for_shipstation(shipment: Shipment) -> TShipstationData:
    shipstation_data = shipment.shipstation_data or {}
    data = TShipstationData(
        validate_address="no_validation",
        external_shipment_id=str(
            shipment.order.code if shipment.order else shipment.pk
        ),
        shipment_status=_SHIPMENT_STATUS_MAP.get(shipment.status.lower(), "pending"),
        create_sales_order=True,
        carrier_id=shipstation_data.get("carrier_id", ""),
        requested_shipment_service=shipstation_data.get(
            "requested_shipment_service", ""
        ),
        store_id=os.getenv("SHIPSTATION_STORE_ID"),
        notes_from_buyer="LFB Shipment",
        notes_for_gift="",
        is_gift=False,
        zone=shipment.zone,
        display_scheme="paperless",
        assigned_user="",
        order_date=_shipstation_date(shipment.order_date),
        deliver_by_date=_deliver_by_date_for_shipment(shipment),
    )
    _fill_route(data, shipment)
    data.items = _create_items(shipment)
    return data


def create_shipstation_shipment(
    shipment_data: TShipstationData,
) -> dict[str, Any] | None:
    if (
        getattr(shipment_data.ship_to, "country_code", "") == "US"
        and not shipment_data.carrier_id
    ):
        "if the ship_to address is in the US and the carrier_id is not set, then set the carrier_id to Fedex and the service_code to fedex_ground"
        shipment_data.carrier_id = "se-173244"  # Fedex
        shipment_data.service_code = "fedex_ground"

    return _invoke(
        "POST",
        "/v2/shipments",
        {"shipments": [shipment_data.dump()]},
    )


def update_shipstation_shipment(
    shipment_id: str,
    shipment_data: TShipstationData,
) -> dict[str, Any] | None:
    return _invoke(
        "PUT",
        f"/v2/shipments/{shipment_id}",
        shipment_data.dump(),
    )


def create_or_update_shipstation_order_for_shipment(
    shipment: Shipment,
) -> dict[str, Any] | None:
    shipment_data = format_shipment_for_shipstation(shipment)
    address_validation = _apply_validated_addresses(shipment_data)
    shipment.shipstation_data = {
        **(shipment.shipstation_data or {}),
        **address_validation,
    }
    if not shipment.shipstation_shipment_id:
        response = create_shipstation_shipment(shipment_data)
    else:
        response = update_shipstation_shipment(
            shipment.shipstation_shipment_id, shipment_data
        )

    update_fields = ["shipstation_data", "updated_at"]

    if response:
        ss_shipment = (
            response.get("shipments", [{}])[0] or response
        )  # creates return a list of shipments, so we need to get the first one. update returns a single shipment.
        shipment.is_shipstation_order = True
        shipment.shipstation_shipment_id = ss_shipment["shipment_id"]
        update_fields.extend(["is_shipstation_order", "shipstation_shipment_id"])

        tracking_number = ss_shipment.get("tracking_number") or ""
        if not tracking_number:
            for package in ss_shipment.get("packages") or []:
                tracking_number = package.get("tracking_number") or ""
                if tracking_number:
                    break
        if tracking_number:
            shipment.tracking_number = str(tracking_number).strip()
            update_fields.append("tracking_number")

        sales_order_id = ""
        for ss_item in ss_shipment.get("items") or []:
            sales_order_id = (ss_item.get("sales_order_id") or "").strip()
            if sales_order_id:
                break
        if sales_order_id:
            shipment.shipstation_sales_order_id = sales_order_id
            update_fields.append("shipstation_sales_order_id")

    shipment.save(update_fields=update_fields)

    if not response:
        return None

    return {
        **response,
        **address_validation,
    }


def list_shipstation_stores(from_cache: bool = True) -> list[dict[str, Any]]:
    cache_key = "shipstation_stores"
    if from_cache:
        cached_data = cache.get(cache_key)
        if cached_data:
            return cached_data
    response = httpx.get(
        f"{SHIPSTATION_API_URL_V1}/stores", auth=(v1_api_key, v1_api_secret)
    )
    response.raise_for_status()
    data = response.json()
    cache.set(cache_key, data, timeout=60 * 60 * 24)
    return data


def get_shipment_details(shipstation_shipment_id: str) -> dict[str, Any] | None:
    response = _invoke(
        "GET",
        f"/v2/shipments/{shipstation_shipment_id}",
    )
    return response if isinstance(response, dict) else None


def get_label_details(label_id: str):
    response = _invoke("GET", path=f"/v2/labels/{label_id}")
    return response if isinstance(response, dict) else None


class ShipstationOrder:
    @staticmethod
    def create_shipment_from_shipstation_payload(
        data: TShipstationData,
    ) -> Literal["created", "skipped"]:
        found_store = next(
            filter(
                lambda s: (
                    str(s.get("storeId"))
                    == str(data.store_id).removeprefix("se-").strip()
                ),
                list_shipstation_stores(from_cache=False),
            ),
            {},
        )
        if found_store.get("marketplaceName", "").lower() == "shopify":
            if co := COrder.objects.filter(
                additional_info__shopify_order_number=data.shipment_number,
                client__company__shipstation_store_id=data.scout_store_id,
            ).first():
                shipment = Shipment(
                    task=co.task,
                    tracking_number=data.tracking_number,
                    order=co,
                    order_date=data.order_date,
                    status=data.scout_status,
                    client=co.client,
                    ship_from_address_id=data.scout_warehouse_address,
                    return_to_address_id=data.scout_warehouse_address,
                    service=data.requested_shipment_service,
                    packages=data.scout_packages.model_dump(),
                    due_date=data.deliver_by_date,
                    is_shipstation_order=True,
                    shipstation_shipment_id=data.shipment_id,
                    subtotal=data.subtotal,
                    shipping_amount=data.shipping_paid.amount
                    if data.shipping_paid
                    else 0,
                    tax_amount=data.tax_paid.amount if data.tax_paid else 0,
                    amount_paid=data.amount_paid.amount if data.amount_paid else 0,
                    shipstation_sales_order_id=data.sales_order_id,
                    end_customer_address=data.ship_to.to_scout_custom_address()
                    if data.ship_to
                    else None,
                    zone=data.zone,
                    shipstation_data={
                        "carrier_id": data.carrier_id,
                        "is_valid_return_to_address": None,
                        "is_valid_ship_to_address": None,
                        "is_valid_ship_from_address": None,
                    },
                )
                product_q = Q(client_id=co.client_id)
                if co.client.company_id:
                    product_q |= Q(company_id=co.client.company_id)

                sku_to_find = [i.sku for i in data.items]
                products_in_shipment = (
                    FinishedProduct.objects.filter(product_q)
                    .filter(sku__in=sku_to_find)
                    .values("id", "sku")
                )
                to_create_shipment_items = []
                for i in list(data.items):
                    matched_product = next(
                        (x for x in products_in_shipment if x["sku"] == i.sku),
                        None,
                    )
                    if matched_product:
                        to_create_shipment_items.append(
                            ShipmentItem(
                                shipment=shipment,
                                product_id=matched_product["id"],
                                quantity=i.quantity,
                                unit_price=i.unit_price,
                            )
                        )
                        data.items.remove(i)

                shipment.custom_items = [
                    CustomItemSchema(
                        name=item.name,
                        sku=item.sku,
                        unit_price=item.unit_price,
                        quantity=item.quantity,
                    )
                    for item in data.items
                ]
                shipment.save()
                ShipmentItem.objects.bulk_create(to_create_shipment_items)
                return "created"
        return "skipped"


class ShipstationWebhook:
    endpoint = "/v2/environment/webhooks"

    class WebhookData(BaseModel):
        webhook_id: str | None = ""
        name: str
        url: str = f"{APP_URL}/api/v1/client/shipments/callback/shipstation/"
        event: Literal[
            "batch",
            "carrier_connected",
            "order_source_refresh_complete",
            "rate",
            "report_complete",
            "sales_orders_imported",
            "track",
            "batch_processed_v2",
            "fulfillment_rejected_v2",
            "fulfillment_shipped_v2",
            "label_created_v2",
            "shipment_created_v2",
            "track_event_v2",
        ]
        store_id: int | None = None

    @staticmethod
    def get(webhook_id: str) -> dict[str, Any] | None:
        response = _invoke(
            "GET",
            f"{ShipstationWebhook.endpoint}/{webhook_id}",
        )
        return response if isinstance(response, dict) else None

    @staticmethod
    def list() -> list[WebhookData]:
        response = _invoke(
            "GET",
            ShipstationWebhook.endpoint,
        )
        if not isinstance(response, list):
            return []
        return [
            ShipstationWebhook.WebhookData.model_validate(webhook)
            for webhook in response
        ]

    @staticmethod
    def create(webhook_data: WebhookData) -> dict[str, Any] | None:
        response = _invoke(
            "POST",
            ShipstationWebhook.endpoint,
            webhook_data.model_dump(exclude_none=True, exclude={"webhook_id"}),
        )
        return response if isinstance(response, dict) else None

    @staticmethod
    def update(webhook_data: WebhookData) -> dict[str, Any] | None:
        response = _invoke(
            "PUT",
            f"{ShipstationWebhook.endpoint}/{webhook_data.webhook_id}",
            webhook_data.model_dump(exclude_none=True, exclude={"webhook_id"}),
        )
        return response if isinstance(response, dict) else None

    @staticmethod
    def delete(webhook_id: str) -> dict[str, Any] | None:
        response = _invoke(
            "DELETE",
            f"{ShipstationWebhook.endpoint}/{webhook_id}",
        )
        return response if isinstance(response, dict) else None

    @staticmethod
    def handle_shipment_created_v2(callback_data: dict[str, Any]) -> None:
        url = callback_data.get("resource_url")
        if not url:
            logger.error("SHIPMENT_CREATED_V2 webhook missing resource_url")
            return

        created = 0
        skipped = 0
        while url:
            response = _invoke("GET", url=url)
            if not isinstance(response, dict):
                logger.error("Failed to fetch ShipStation shipment batch: %s", url)
                break

            for ss_shipment in response.get("shipments") or []:
                if not isinstance(ss_shipment, dict):
                    continue
                try:
                    payload = TShipstationData.model_validate(ss_shipment)
                except PydanticValidationError as exc:
                    logger.error(
                        "Invalid ShipStation shipment payload: %s",
                        exc,
                    )
                    skipped += 1
                    continue
                result = ShipstationOrder.create_shipment_from_shipstation_payload(
                    payload
                )
                if result == "created":
                    created += 1
                else:
                    skipped += 1

            next_link = (response.get("links") or {}).get("next") or {}
            url = next_link.get("href") if isinstance(next_link, dict) else None

        logger.info(
            "SHIPMENT_CREATED_V2 processed: created=%s skipped=%s",
            created,
            skipped,
        )

    @staticmethod
    def handle_track_event_v2(callback_data: dict[str, Any]) -> None:
        # first check the callback data, if shipment is found from the tracking number, use that to find shipment. if not, use label id to find shipstation shipment id and find shipment.

        def _set_value_if_changed(shipment: Shipment, field: str, value: Any):
            if getattr(shipment, field) != value:
                setattr(shipment, field, value)
                return field
            return

        def _get_label_id_from_resource_url(resource_url: str) -> str:
            label_from_index = resource_url.split("/")[-2]
            label_from_regex = re.search(r"(se-(\d+))", resource_url)
            return (
                label_from_index
                if label_from_index.startswith("se-")
                else label_from_regex.group(1)
                if label_from_regex
                else ""
            )

        data = callback_data.get("data", {})
        label_id = _get_label_id_from_resource_url(
            callback_data.get("resource_url", "")
        )

        shipment = Shipment.objects.filter(
            tracking_number=data.get("tracking_number")
        ).first()

        if not shipment:
            label_details = get_label_details(label_id)
            shipment = Shipment.objects.filter(
                shipstation_shipment_id=label_details.get("shipment_id")
            ).first()

        if not shipment:
            logger.error(
                f"Shipment not found for tracking number {data.get('tracking_number')} and label id {label_id}"
            )
            return

        update_fields = []

        raw_eta = data.get("estimated_delivery_date")
        eta_date = None
        if raw_eta:
            dt = parse_datetime(raw_eta) if isinstance(raw_eta, str) else None
            eta_date = dt.date() if dt else parse_date(raw_eta)

        fields_value_mapping = {
            "tracking_number": data.get("tracking_number"),
            "tracking_url": data.get("tracking_url"),
            "estimated_delivery_date": eta_date,
            "status": SHIPSTATION_TRACKING_DETAIL_STATUS_MAPPING.get(
                data.get("status_detail_code", ""), shipment.status
            ),
            "status_description": data.get("status_detail_description"),
        }

        for field, value in fields_value_mapping.items():
            if value:
                changed = _set_value_if_changed(shipment, field, value)
                if changed:
                    update_fields.append(changed)
        if update_fields:
            shipment.save(update_fields=update_fields)
            return shipment

    @staticmethod
    def ensure_shipstation_webhook_exists() -> None:
        callback_url = f"{APP_URL}/api/v1/client/shipments/callback/shipstation/"
        required_events = ("shipment_created_v2", "track_event_v2", "label_created_v2")
        existing_events = {
            webhook.event
            for webhook in ShipstationWebhook.list()
            if webhook.url == callback_url
        }
        for event in required_events:
            if event not in existing_events:
                ShipstationWebhook.create(
                    ShipstationWebhook.WebhookData(
                        name=f"Scout {event}",
                        url=callback_url,
                        event=event,
                    )
                )
