import json
import logging
import os
from datetime import date, datetime
from typing import Any

import httpx
import requests
from environs import Env
from pydantic import BaseModel, Field

from client.constants import ShipmentStatusChoices
from client.models import Shipment
from client.schemas import EndCustomerAddressSchema
from client.utils import get_product_name
from inventory.constants import VariantTypeChoices
from inventory.models import Product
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
    "Not Yet In System": ShipmentStatusChoices.PENDING,
    "Delivered To The Collection Location": ShipmentStatusChoices.DELIVERED,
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


class TShipstationAddress(BaseModel):
    name: str
    phone: str
    email: str
    address_line1: str
    address_line2: str = ""
    city_locality: str
    state_province: str
    postal_code: str
    country_code: str = ""
    address_residential_indicator: str = "unknown"
    shipstation_address_id: str = ""


class TShipstationWeight(BaseModel):
    value: float
    unit: str


class TShipstationDimensions(BaseModel):
    unit: str = "inch"
    length: float
    width: float
    height: float


class TShipstationPackage(BaseModel):
    weight: TShipstationWeight
    dimensions: TShipstationDimensions | None = None


class TShipstationItemOption(BaseModel):
    name: str
    value: str


class TShipstationItem(BaseModel):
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


class TShipstationData(BaseModel):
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

    def dump(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


def _headers() -> dict[str, str]:
    if not v2_api_key:
        raise ValueError("SHIPSTATION_V2_API_KEY is not set")
    return {
        "Content-Type": "application/json",
        "API-Key": v2_api_key,
    }


def _invoke(
    method: str,
    path: str,
    payload: Any | None = None,
    params: Any | None = None,
) -> Any | None:
    try:
        kwargs: dict[str, Any] = {
            "headers": _headers(),
            "timeout": 30,
        }
        if payload is not None:
            kwargs["json"] = payload
        url = f"{SHIPSTATION_API_URL_V2}{path}"
        safe_headers = {
            **kwargs["headers"],
            "API-Key": "***",
        }
        logger.info(
            "ShipStation request %s %s\nheaders=%s\nbody=%s",
            method.upper(),
            url,
            json.dumps(safe_headers, indent=2),
            json.dumps(payload, indent=2, default=str) if payload is not None else None,
        )
        response = requests.request(
            method.upper(),
            url,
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
            path,
            exc,
            f" - {body}" if body else "",
        )
        return None
    except requests.RequestException as exc:
        logger.error(
            "Failed to invoke ShipStation API %s %s: %s", method.upper(), path, exc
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
            item_data.options = [TShipstationItemOption(name="Color", value=item.color)]
        items.append(item_data)
    return items


def _create_items(shipment: Shipment) -> list[TShipstationItem]:
    items: list[TShipstationItem] = []
    for item in shipment.items.select_related("product", "product__parent"):
        product = item.product
        parent = getattr(product, "parent", None)
        item_data = TShipstationItem(
            name=parent.name if parent else "Unknown Product",
            quantity=item.quantity,
            sku=product.sku or "no-sku",
        )
        if item.unit_price:
            item_data.unit_price = float(item.unit_price)
        if item.amount:
            item_data.shipping_amount = float(item.amount)

        options: list[TShipstationItemOption] = []
        if item.color:
            options.append(TShipstationItemOption(name="Color", value=item.color))
        if product.name:
            options.append(TShipstationItemOption(name="variant", value=product.name))
        if getattr(product, "size", None):
            options.append(TShipstationItemOption(name="Size", value=product.size))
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
        if color := custom_item.get("color"):
            name += f" {color}"
        if size := custom_item.get("size"):
            name += f"-{size}"
        item_data = TShipstationItem(
            name=name,
            quantity=custom_item.get("quantity", 0),
            sku=custom_item.get("sku", ""),
            unit_price=custom_item.get("unit_price"),
        )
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


def list_shipstation_stores():
    response = httpx.get(
        f"{SHIPSTATION_API_URL_V1}/stores", auth=(v1_api_key, v1_api_secret)
    )
    response.raise_for_status()
    return response.json()


def get_shipment_details(shipstation_shipment_id: str) -> dict[str, Any] | None:
    response = _invoke(
        "GET",
        f"/v2/shipments/{shipstation_shipment_id}",
    )
    return response if isinstance(response, dict) else None
