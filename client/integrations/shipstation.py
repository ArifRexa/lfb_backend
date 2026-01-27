import logging
import requests
from django.conf import settings
from typing import Dict, Any, Optional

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
    api_key = getattr(settings, "SHIPSTATION_API_KEY", None)
    if not api_key:
        logger.error("SHIPSTATION_API_KEY not found in settings")
        return None

    # Define the ShipStation API endpoint
    url = getattr(
        settings, "SHIPSTATION_API_URL", "https://ssapi.shipstation.com/shipments"
    )

    # For ShipStation API, we need to use basic authentication with API key and secret
    # The API key and secret are usually provided as username:password in basic auth
    api_secret = getattr(settings, "SHIPSTATION_API_SECRET", "")

    headers = {
        "Content-Type": "application/json",
    }

    # Use basic authentication with API key and secret
    from requests.auth import HTTPBasicAuth

    auth = HTTPBasicAuth(api_key, api_secret)

    payload = {"shipments": [shipment_data]}

    try:
        response = requests.post(url, json=payload, headers=headers, auth=auth)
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
        "shipment_status": map_shipment_status(
            shipment_instance.status
        ),  # Map Django status to ShipStation status
        "create_sales_order": True,  # Default to create sales order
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

        # For shipping cost, check if it's stored in the order or shipment
        # Since there's no direct shipping cost field in the models, we'll skip for now
        # unless you have a custom field somewhere

    # Add ship_to address if available (REQUIRED FIELD)
    if shipment_instance.ship_to_address:
        shipment_data["ship_to"] = {
            "name": shipment_instance.ship_to_address.name or "Unknown Customer",
            "phone": shipment_instance.ship_to_address.phone or "000-000-0000",
            "email": shipment_instance.ship_to_address.email or "unknown@example.com",
            "company_name": shipment_instance.ship_to_address.company or "",
            "address_line1": shipment_instance.ship_to_address.address_line1
            or "Unknown Address",
            "address_line2": shipment_instance.ship_to_address.address_line2 or "",
            "city_locality": shipment_instance.ship_to_address.city or "Unknown City",
            "state_province": shipment_instance.ship_to_address.state
            or "Unknown State",
            "postal_code": shipment_instance.ship_to_address.postal_code or "00000",
            "country_code": shipment_instance.ship_to_address.country
            or "US",  # Default to US
            "address_residential_indicator": shipment_instance.ship_to_address.is_residential,  # Default value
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
            "city_locality": "Unknown City",
            "state_province": "Unknown State",
            "postal_code": "00000",
            "country_code": "US",
            "address_residential_indicator": "unknown",
        }

    # Add ship_from address if available (REQUIRED FIELD)
    if shipment_instance.ship_from_address:
        shipment_data["ship_from"] = {
            "name": shipment_instance.ship_from_address.name or "Unknown Sender",
            "phone": shipment_instance.ship_from_address.phone or "000-000-0000",
            "email": shipment_instance.ship_from_address.email or "unknown@example.com",
            "company_name": shipment_instance.ship_from_address.company or "",
            "address_line1": shipment_instance.ship_from_address.address_line1
            or "Unknown Address",
            "address_line2": shipment_instance.ship_from_address.address_line2 or "",
            "city_locality": shipment_instance.ship_from_address.city or "Unknown City",
            "state_province": shipment_instance.ship_from_address.state
            or "Unknown State",
            "postal_code": shipment_instance.ship_from_address.postal_code or "00000",
            "country_code": shipment_instance.ship_from_address.country or "US",
            "address_residential_indicator": shipment_instance.ship_from_address.is_residential,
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
            "city_locality": "Unknown City",
            "state_province": "Unknown State",
            "postal_code": "00000",
            "country_code": "US",
            "address_residential_indicator": "unknown",
        }

    # Add packages information (REQUIRED FIELD) - this is a simplified version
    # You might need to customize this based on your actual package data
    if hasattr(shipment_instance, "packages") and shipment_instance.packages.exists():
        # If you have a packages model, use that data
        shipment_data["packages"] = []
        for pkg in shipment_instance.packages.all():
            package_info = {
                "package_code": getattr(pkg, "package_code", "package"),
                "weight": {
                    "value": getattr(pkg, "weight", 1.0),
                    "unit": getattr(pkg, "weight_unit", "pound"),
                },
                "dimensions": {
                    "unit": getattr(pkg, "dimension_unit", "inch"),
                    "length": getattr(pkg, "length", 10),
                    "width": getattr(pkg, "width", 8),
                    "height": getattr(pkg, "height", 6),
                },
            }

            # Add insured_value if available
            if hasattr(pkg, "insured_value") and pkg.insured_value is not None:
                package_info["insured_value"] = {
                    "currency": "USD",
                    "amount": float(pkg.insured_value),
                }

            # Add label_messages if available
            label_messages = {}
            if hasattr(pkg, "reference1") and pkg.reference1:
                label_messages["reference1"] = pkg.reference1
            if hasattr(pkg, "reference2") and pkg.reference2:
                label_messages["reference2"] = pkg.reference2
            if hasattr(pkg, "reference3") and pkg.reference3:
                label_messages["reference3"] = pkg.reference3

            if label_messages:
                package_info["label_messages"] = label_messages

            shipment_data["packages"].append(package_info)
    else:
        # Default package if no packages model exists
        default_package = {
            "package_code": "package",
            "weight": {"value": 1.0, "unit": "pound"},
            "dimensions": {"unit": "inch", "length": 10, "width": 8, "height": 6},
        }

        # Add label messages if available in shipment (if you have such fields)
        label_messages = {}
        # If you have reference fields in your shipment model, uncomment and adjust:
        # if hasattr(shipment_instance, 'reference1') and shipment_instance.reference1:
        #     label_messages["reference1"] = shipment_instance.reference1
        # if hasattr(shipment_instance, 'reference2') and shipment_instance.reference2:
        #     label_messages["reference2"] = shipment_instance.reference2
        # if hasattr(shipment_instance, 'reference3') and shipment_instance.reference3:
        #     label_messages["reference3"] = shipment_instance.reference3

        if label_messages:
            default_package["label_messages"] = label_messages

        shipment_data["packages"] = [default_package]

    # Add items if available (optional but recommended)
    shipment_data["items"] = []
    for shipment_item in shipment_instance.shipment_items.all():
        order_item = shipment_item.order_item
        item_data = {
            "name": getattr(
                getattr(order_item, "product", None), "name", "Unknown Product"
            )
            or "Unknown Product",
            "quantity": shipment_item.quantity,
            "sku": getattr(getattr(order_item, "product", None), "sku", "") or "",
        }

        # Add unit price if available
        if order_item.unit_price:
            item_data["unit_price"] = float(order_item.unit_price)

        # Add weight information if available in the product
        if hasattr(order_item, "product") and order_item.product:
            # Access the product instance to get its attributes
            product = order_item.product
            # Try to access the product's weight attribute
            # Common field names for weight could be 'weight', 'product_weight', etc.
            weight_value = None
            weight_unit = "pound"  # Default unit

            # Check for various possible weight field names
            for weight_field in ["weight", "product_weight", "weight_value"]:
                if hasattr(product, weight_field) and getattr(product, weight_field):
                    weight_value = getattr(product, weight_field)
                    break

            # Check for weight unit if it exists
            for unit_field in ["weight_unit", "unit", "unit_of_measurement"]:
                if hasattr(product, unit_field) and getattr(product, unit_field):
                    weight_unit = getattr(product, unit_field)
                    break

            if weight_value is not None:
                item_data["weight"] = {
                    "value": float(weight_value),
                    "unit": weight_unit,
                }

        shipment_data["items"].append(item_data)

    # Add products to packages if available
    # This is a simplified approach - you may need to customize based on your actual product structure
    for package in shipment_data["packages"]:
        # Add products to the package if available
        package_products = []
        for shipment_item in shipment_instance.shipment_items.all():
            order_item = shipment_item.order_item
            if hasattr(order_item, "product") and order_item.product:
                product = order_item.product
                product_info = {
                    "description": getattr(product, "name", "Unknown Product"),
                    "quantity": shipment_item.quantity,
                }

                # Add value if unit_price is available
                if order_item.unit_price:
                    product_info["value"] = {
                        "currency": "USD",  # You might want to make this configurable
                        "amount": float(order_item.unit_price),
                    }

                # Add weight if available in the product
                # Common field names for weight could be 'weight', 'product_weight', etc.
                weight_value = None
                weight_unit = "pound"  # Default unit

                # Check for various possible weight field names
                for weight_field in ["weight", "product_weight", "weight_value"]:
                    if hasattr(product, weight_field) and getattr(
                        product, weight_field
                    ):
                        weight_value = getattr(product, weight_field)
                        break

                # Check for weight unit if it exists
                for unit_field in ["weight_unit", "unit", "unit_of_measurement"]:
                    if hasattr(product, unit_field) and getattr(product, unit_field):
                        weight_unit = getattr(product, unit_field)
                        break

                if weight_value is not None:
                    product_info["weight"] = {
                        "value": float(weight_value),
                        "unit": weight_unit,
                    }

                package_products.append(product_info)

        # Only add products array if there are products to include
        if package_products:
            package["products"] = package_products

    return shipment_data
