from client.models import Shipment
import logging
import requests
from django.conf import settings
from typing import Dict, Any, Optional
import os
from client.constants import ShipmentStatusChoices

logger = logging.getLogger(__name__)


SHIPSTATION_TRACKING_STATUS_MAPPING = {
    "Accepted": ShipmentStatusChoices.ACCEPTED,
    "In Transit": ShipmentStatusChoices.IN_TRANSIT,
    "Delivered": ShipmentStatusChoices.DELIVERED,
    "Exception": ShipmentStatusChoices.PENDING,
    # "Unknown": ShipmentStatusChoices.PENDING, # Keep the previous status
    "Not Yet In System": ShipmentStatusChoices.PENDING,
    "Delivered To The Collection Location": ShipmentStatusChoices.DELIVERED,
}


def map_shipment_status(django_status: str) -> str:
    """
    Maps Django shipment status to ShipStation shipment status.

    Args:
        django_status: The status from Django Shipment model

    Returns:
        Corresponding ShipStation status
    """
    # Define mapping from Django statuses to ShipStation statuses
    # ShipStation statuses: "pending", "processing", "label_purchased", "cancelled"
    status_mapping = {
        # Common mappings
        "pending": "pending",
        "processing": "processing",
        "shipped": "label_purchased",  # Shipped means label was purchased
        "in_transit": "label_purchased",  # In transit means label was purchased
        "delivered": "label_purchased",  # Delivered means label was purchased and used
        "cancelled": "cancelled",
        "canceled": "cancelled",  # Alternative spelling
        "on_hold": "pending",  # On hold could be treated as pending
        "ready_to_ship": "processing",  # Ready to ship means processing
        # Add more mappings as needed based on your ShipmentStatusChoices
    }

    # Return the mapped status or default to 'pending'
    return status_mapping.get(django_status.lower(), "pending")


def create_shipstation_shipment(
    shipment_data: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """
    Creates a shipment in ShipStation using the provided shipment data.

    Args:
        shipment_data: Dictionary containing shipment information formatted for ShipStation API

    Returns:
        Response from ShipStation API or None if request failed
    """
    # Get the API key from settings
    api_key = os.getenv("SHIPSTATION_API_KEY")

    # Use the v2 API endpoint as in the test
    url = os.getenv("SHIPSTATION_API_URL")

    headers = {
        "Content-Type": "application/json",
        "api-key": api_key,
    }

    payload = {"shipments": [shipment_data]}

    try:
        response = requests.post(url, json=payload, headers=headers)
        response.raise_for_status()  # Raise an exception for bad status codes

        logger.info(f"Successfully created shipment in ShipStation: {response.json()}")
        return response.json()

    except requests.exceptions.RequestException as e:
        logger.error(f"Failed to create shipment in ShipStation: {str(e)}")
        logger.error(
            f"Response content: {getattr(e.response, 'text', 'No response content')}"
        )
        logger.error(
            f"Response status code: {getattr(e.response, 'status_code', 'No status code')}"
        )
        return None
    except Exception as e:
        logger.error(
            f"Unexpected error when creating shipment in ShipStation: {str(e)}"
        )
        return None


def format_shipment_for_shipstation(shipment_instance) -> Dict[str, Any]:
    """
    Formats a Django Shipment instance to match ShipStation API requirements.

    Args:
        shipment_instance: Django Shipment model instance

    Returns:
        Dictionary formatted for ShipStation API
    """
    # Map Django shipment fields to ShipStation fields
    shipment_data = {
        "validate_address": "no_validation",  # Default validation setting
        "external_shipment_id": str(shipment_instance.id)
        if shipment_instance.id
        else None,  # Using Django ID as external ID
        "shipment_status": map_shipment_status(shipment_instance.status),
        "create_sales_order": True,
        # Additional fields from test.py
        "carrier_id": getattr(settings, "SHIPSTATION_CARRIER_ID", ""),
        "store_id": os.getenv("SHIPSTATION_STORE_ID"),
        "notes_from_buyer": getattr(
            shipment_instance, "notes_from_buyer", "LFB Shipment"
        ),
        "notes_for_gift": getattr(shipment_instance, "notes_for_gift", ""),
        "is_gift": getattr(shipment_instance, "is_gift", False),
        "zone": getattr(shipment_instance, "zone", 0),
        "display_scheme": getattr(shipment_instance, "display_scheme", "paperless"),
        "assigned_user": getattr(shipment_instance, "assigned_user", ""),
    }

    # Add tracking number if available
    if shipment_instance.tracking_number:
        shipment_data["tracking_number"] = shipment_instance.tracking_number

    # Add financial information (amount_paid, shipping_paid, tax_paid) if available in your models
    # These would typically come from the bill linked to the order
    order = shipment_instance.order
    if order:
        # Check if there's a bill linked to this order that contains financial data
        bill = getattr(order, "bills", None)
        if bill and bill.exists():
            bill_instance = bill.first()  # Get the first bill associated with the order
            # Add amount_paid using the total_amount from the bill
            if hasattr(bill_instance, "total_amount") and bill_instance.total_amount:
                shipment_data["amount_paid"] = {
                    "currency": "USD",  # You might want to make this configurable
                    "amount": float(bill_instance.total_amount),
                }

            # Add tax_paid using the tax_amount from the bill
            if hasattr(bill_instance, "tax_amount") and bill_instance.tax_amount:
                shipment_data["tax_paid"] = {
                    "currency": "USD",  # You might want to make this configurable
                    "amount": float(bill_instance.tax_amount),
                }

    # Add ship_to address if available (REQUIRED FIELD)
    if shipment_instance.ship_to_address:
        shipment_data["ship_to"] = {
            "name": shipment_instance.ship_to_address.name or "Unknown Customer",
            "phone": shipment_instance.ship_to_address.phone or "000-000-0000",
            "email": shipment_instance.ship_to_address.email or "unknown@example.com",
            "address_line1": shipment_instance.ship_to_address.address_line1
            or "Unknown Address",
            "address_line2": shipment_instance.ship_to_address.address_line2 or "",
            "address_line3": getattr(
                shipment_instance.ship_to_address, "address_line3", ""
            ),
            "city_locality": shipment_instance.ship_to_address.city or "Unknown City",
            "state_province": shipment_instance.ship_to_address.state
            or "Unknown State",
            "postal_code": "4000",
            "country_code": "CA",  # Default to US
            "address_residential_indicator": "yes"
            if shipment_instance.ship_to_address.is_residential
            else "unknown",
            "instructions": getattr(
                shipment_instance.ship_to_address, "instructions", ""
            ),
            "geolocation": getattr(
                shipment_instance.ship_to_address, "geolocation", []
            ),
        }
    else:
        # Provide default required values if no address is available
        shipment_data["ship_to"] = {
            "name": "Unknown Customer",
            "phone": "000-000-0000",
            "email": "unknown@example.com",
            "company_name": "",
            "address_line1": "Unknown Address",
            "address_line2": "",
            "address_line3": "",
            "city_locality": "Unknown City",
            "state_province": "Unknown State",
            "postal_code": "00000",
            "country_code": "US",
            "address_residential_indicator": "unknown",
            "instructions": "",
            "geolocation": [],
        }

    # Add ship_from address if available (REQUIRED FIELD)
    if shipment_instance.ship_from_address:
        shipment_data["ship_from"] = {
            "name": shipment_instance.ship_from_address.name or "Unknown Sender",
            "phone": shipment_instance.ship_from_address.phone or "000-000-0000",
            "email": shipment_instance.ship_from_address.email or "unknown@example.com",
            "address_line1": shipment_instance.ship_from_address.address_line1
            or "Unknown Address",
            "address_line2": shipment_instance.ship_from_address.address_line2 or "",
            "address_line3": getattr(
                shipment_instance.ship_from_address, "address_line3", ""
            ),
            "city_locality": shipment_instance.ship_from_address.city or "Unknown City",
            "state_province": shipment_instance.ship_from_address.state
            or "Unknown State",
            "postal_code": "38126",
            "country_code": "US",
            "address_residential_indicator": "yes"
            if shipment_instance.ship_from_address.is_residential
            else "unknown",
            "instructions": getattr(
                shipment_instance.ship_from_address, "instructions", ""
            ),
        }
    else:
        # Provide default required values if no address is available
        shipment_data["ship_from"] = {
            "name": "Unknown Sender",
            "phone": "000-000-0000",
            "email": "unknown@example.com",
            "company_name": "",
            "address_line1": "Unknown Address",
            "address_line2": "",
            "address_line3": "",
            "city_locality": "Unknown City",
            "state_province": "Unknown State",
            "postal_code": "00000",
            "country_code": "US",
            "address_residential_indicator": "unknown",
            "instructions": "",
        }

    # Add items from shipment
    items = []
    if hasattr(shipment_instance, "items"):
        for shipment_item in shipment_instance.items.all():
            item_data = {
                "name": shipment_item.product.parent.name
                if hasattr(shipment_item.product, "parent")
                else "Unknown Product",
                "quantity": shipment_item.quantity,
            }

            # Add SKU if available on the product
            if hasattr(shipment_item.product, "sku") and shipment_item.product.sku:
                item_data["sku"] = shipment_item.product.sku

            # Add unit price if available
            if shipment_item.unit_price:
                item_data["unit_price"] = float(shipment_item.unit_price)

            if shipment_item.amount:
                item_data["shipping_amount"] = float(shipment_item.amount)

            # Add options for color and other variants
            options = []
            if shipment_item.color:
                options.append({"name": "Color", "value": shipment_item.color})

            if shipment_item.product.name:
                options.append({"name": "variant", "value": shipment_item.product.name})

            # Add any other product attributes as options
            # You can extend this based on your product model attributes
            if hasattr(shipment_item.product, "size") and shipment_item.product.size:
                options.append({"name": "Size", "value": shipment_item.product.size})

            if options:
                item_data["options"] = options

            # Add external order item ID if linked to an order item
            if shipment_item.client_order_item:
                item_data["external_order_item_id"] = str(
                    shipment_item.client_order_item.id
                )

            # Add product ID
            if shipment_item.product.id:
                item_data["product_id"] = str(shipment_item.product.id)

            # Add image URL if product has one
            if (
                hasattr(shipment_item.product, "image_url")
                and shipment_item.product.image_url
            ):
                item_data["image_url"] = shipment_item.product.image_url

            # Add weight if product has weight information
            if (
                hasattr(shipment_item.product, "weight")
                and shipment_item.product.weight
            ):
                item_data["weight"] = {
                    "value": float(shipment_item.product.weight),
                    "unit": getattr(shipment_item.product, "weight_unit", "ounce"),
                }

            items.append(item_data)

    shipment_data["items"] = items

    return shipment_data


def _tracking_number_from_shipstation_shipment(
    shipstation_shipment: dict[str, Any],
) -> str:
    tracking_number = shipstation_shipment.get("tracking_number")
    if tracking_number:
        tracking_number = str(tracking_number).strip()
        if tracking_number:
            return tracking_number

    for package in shipstation_shipment.get("packages") or []:
        package_tracking = package.get("tracking_number")
        if package_tracking:
            package_tracking = str(package_tracking).strip()
            if package_tracking:
                return package_tracking

    return ""


def _sales_order_id_from_shipstation_shipment(
    shipstation_shipment: dict[str, Any],
) -> str:
    for item in shipstation_shipment.get("items") or []:
        sales_order_id = item.get("sales_order_id")
        if sales_order_id:
            sales_order_id = str(sales_order_id).strip()
            if sales_order_id:
                return sales_order_id
    return ""


def create_shipstation_order_for_shipment(shipment: Shipment) -> dict[str, Any] | None:
    shipment_data = format_shipment_for_shipstation(shipment)
    shipstation_response = create_shipstation_shipment(shipment_data)
    if shipstation_response:
        shipstation_shipment = shipstation_response["shipments"][0]
        update_fields = ["is_shipstation_order", "updated_at"]
        shipment.is_shipstation_order = True
        shipment.shipstation_shipment_id = shipstation_shipment["shipment_id"]
        update_fields.append("shipstation_shipment_id")

        tracking_number = _tracking_number_from_shipstation_shipment(
            shipstation_shipment
        )
        if tracking_number:
            shipment.tracking_number = tracking_number
            update_fields.append("tracking_number")

        sales_order_id = _sales_order_id_from_shipstation_shipment(
            shipstation_shipment
        )
        if sales_order_id:
            shipment.shipstation_sales_order_id = sales_order_id
            update_fields.append("shipstation_sales_order_id")

        shipment.save(update_fields=update_fields)
    return shipstation_response
