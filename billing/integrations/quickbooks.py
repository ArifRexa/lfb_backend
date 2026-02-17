import logging
import requests
from typing import Dict, Any, Optional
import os
from decimal import Decimal

logger = logging.getLogger(__name__)


def get_valid_access_token() -> Optional[str]:
    """
    Get a valid QuickBooks access token.
    First checks environment variable, then falls back to database/cache if available.
    
    Returns:
        Valid access token or None
    """
    access_token = os.getenv("QUICKBOOKS_ACCESS_TOKEN")
    
    if not access_token:
        logger.error("❌ QUICKBOOKS_ACCESS_TOKEN environment variable is not set!")
        logger.error("Please set it in your .env file or environment variables")
        return None
    
    # Basic validation - check if token looks valid (not empty or placeholder)
    if access_token in ["", "your_token_here", "PLACEHOLDER"]:
        logger.error("❌ QUICKBOOKS_ACCESS_TOKEN appears to be a placeholder. Please set a real token.")
        return None
    
    logger.info(f"✅ Access token found (length: {len(access_token)})")
    return access_token


def search_quickbooks_customer_by_email(email: str, company_id: str = None, access_token: str = None) -> Optional[Dict[str, Any]]:
    """
    Search for a customer in QuickBooks by email address.
    
    Args:
        email: Customer email to search for
        company_id: QuickBooks company ID
        access_token: QuickBooks access token
        
    Returns:
        Customer data if found, None otherwise
    """
    if not company_id:
        company_id = os.getenv("QUICKBOOKS_COMPANY_ID")
    
    if not access_token:
        access_token = get_valid_access_token()
    
    if not company_id or not access_token:
        logger.error("❌ Missing QuickBooks credentials (company_id or access_token)")
        logger.error("Please check your .env file has:")
        logger.error("  - QUICKBOOKS_COMPANY_ID")
        logger.error("  - QUICKBOOKS_ACCESS_TOKEN")
        return None
    
    if not email:
        logger.error("Email is required to search customer")
        return None
    
    # QuickBooks query to find customer by email
    query = f"select * from Customer where PrimaryEmailAddr = '{email}'"
    
    url = f"https://sandbox-quickbooks.api.intuit.com/v3/company/{company_id}/query"
    
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }
    
    params = {
        "query": query,
        "minorversion": "75"
    }
    
    logger.info(f"Searching QuickBooks for customer with email: {email}")
    
    try:
        response = requests.get(url, headers=headers, params=params, timeout=30)
        
        if response.status_code == 200:
            data = response.json()
            customers = data.get("QueryResponse", {}).get("Customer", [])
            
            if customers and len(customers) > 0:
                customer = customers[0]
                logger.info(f"✅ Found existing QuickBooks customer: {customer.get('DisplayName')} (ID: {customer.get('Id')})")
                return customer
            else:
                logger.info(f"No QuickBooks customer found with email: {email}")
                return None
        
        elif response.status_code == 401:
            logger.error("❌ AUTHENTICATION FAILED - Your QuickBooks access token has EXPIRED!")
            logger.error("=" * 80)
            logger.error("TO FIX THIS:")
            logger.error("1. Go to QuickBooks Developer Portal: https://developer.intuit.com/")
            logger.error("2. Sign in and go to your app")
            logger.error("3. Get a new Access Token (OAuth Playground or refresh your token)")
            logger.error("4. Update your .env file with the new token:")
            logger.error("   QUICKBOOKS_ACCESS_TOKEN=your_new_token_here")
            logger.error("5. Restart your Django server")
            logger.error("=" * 80)
            return None
        
        else:
            logger.error(f"Failed to search QuickBooks customer: {response.status_code}")
            logger.error(f"Response: {response.text}")
            return None
            
    except requests.exceptions.Timeout:
        logger.error("❌ Request to QuickBooks timed out")
        return None
    except requests.exceptions.ConnectionError:
        logger.error("❌ Could not connect to QuickBooks API")
        return None
    except Exception as e:
        logger.error(f"❌ Error searching QuickBooks customer: {str(e)}")
        return None


def create_quickbooks_customer(customer_data: Dict[str, Any], company_id: str = None, access_token: str = None) -> Optional[Dict[str, Any]]:
    """
    Create a new customer in QuickBooks.
    
    Args:
        customer_data: Customer information formatted for QuickBooks API
        company_id: QuickBooks company ID
        access_token: QuickBooks access token
        
    Returns:
        Created customer data or None if failed
    """
    if not company_id:
        company_id = os.getenv("QUICKBOOKS_COMPANY_ID")
    
    if not access_token:
        access_token = get_valid_access_token()
    
    if not company_id or not access_token:
        logger.error("❌ Missing QuickBooks credentials")
        return None
    
    url = f"https://sandbox-quickbooks.api.intuit.com/v3/company/{company_id}/customer?minorversion=75"
    
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }
    
    import json
    logger.info(f"Creating QuickBooks customer: {json.dumps(customer_data, indent=2)}")
    
    try:
        response = requests.post(url, json=customer_data, headers=headers, timeout=30)
        
        if response.status_code in [200, 201]:
            data = response.json()
            customer = data.get("Customer")
            logger.info(f"✅ Successfully created QuickBooks customer: {customer.get('DisplayName')} (ID: {customer.get('Id')})")
            return customer
        
        elif response.status_code == 401:
            logger.error("❌ AUTHENTICATION FAILED - Your QuickBooks access token has EXPIRED!")
            logger.error("Please get a new access token and update your .env file")
            return None
        
        else:
            logger.error(f"Failed to create QuickBooks customer: {response.status_code}")
            logger.error(f"Response: {response.text}")
            return None
            
    except Exception as e:
        logger.error(f"Error creating QuickBooks customer: {str(e)}")
        return None


def format_customer_for_quickbooks(client_user) -> Dict[str, Any]:
    """
    Format a Django User (client) instance for QuickBooks Customer API.
    
    Args:
        client_user: Django User model instance with role=CLIENT
        
    Returns:
        Dictionary formatted for QuickBooks Customer API
    """
    # Build customer data - DisplayName is required
    customer_data = {
        "DisplayName": client_user.name or client_user.username or client_user.email.split('@')[0],
    }
    
    # Split name into GivenName and FamilyName if possible
    if client_user.name:
        name_parts = client_user.name.split(maxsplit=1)
        customer_data["GivenName"] = name_parts[0]
        if len(name_parts) > 1:
            customer_data["FamilyName"] = name_parts[1]
    else:
        # Use email username as GivenName if no name
        customer_data["GivenName"] = client_user.email.split('@')[0]
    
    # Add email
    if client_user.email:
        customer_data["PrimaryEmailAddr"] = {
            "Address": client_user.email
        }
    
    # Add phone
    if client_user.phone:
        customer_data["PrimaryPhone"] = {
            "FreeFormNumber": client_user.phone
        }
    
    # Add billing address if available
    billing_address = client_user.addresses.filter(is_billing_address=True).first()
    if billing_address:
        customer_data["BillAddr"] = {
            "Line1": billing_address.address_line1,
            "City": billing_address.city,
            "CountrySubDivisionCode": billing_address.state,
            "PostalCode": billing_address.postal_code,
            "Country": "USA"
        }
        
        if billing_address.address_line2:
            customer_data["BillAddr"]["Line2"] = billing_address.address_line2
    
    # Add shipping address if available (and different from billing)
    shipping_address = client_user.addresses.filter(is_shipping_address=True).first()
    if shipping_address and shipping_address != billing_address:
        customer_data["ShipAddr"] = {
            "Line1": shipping_address.address_line1,
            "City": shipping_address.city,
            "CountrySubDivisionCode": shipping_address.state,
            "PostalCode": shipping_address.postal_code,
            "Country": "USA"
        }
        
        if shipping_address.address_line2:
            customer_data["ShipAddr"]["Line2"] = shipping_address.address_line2
    
    logger.info(f"Formatted customer data for QuickBooks: {customer_data}")
    return customer_data


def get_or_create_quickbooks_customer(client_user) -> Optional[str]:
    """
    Search for existing QuickBooks customer by email.
    If not found, create new customer.
    Return the QuickBooks customer ID.
    
    Args:
        client_user: Django User model instance with role=CLIENT
        
    Returns:
        QuickBooks customer ID (string) or None if failed
    """
    if not client_user or not client_user.email:
        logger.error("Client user or email is missing")
        return None
    
    # Search for existing customer by email
    logger.info(f"🔍 Searching for QuickBooks customer with email: {client_user.email}")
    existing_customer = search_quickbooks_customer_by_email(client_user.email)
    
    # If customer exists, return their ID
    if existing_customer:
        customer_id = existing_customer.get("Id")
        logger.info(f"✅ Using existing QuickBooks customer ID: {customer_id}")
        return customer_id
    
    # Customer doesn't exist, create new one
    logger.info(f"❌ Customer not found. Creating new customer for: {client_user.name or client_user.email}")
    customer_data = format_customer_for_quickbooks(client_user)
    new_customer = create_quickbooks_customer(customer_data)
    
    if new_customer:
        customer_id = new_customer.get("Id")
        logger.info(f"✅ Created new QuickBooks customer with ID: {customer_id}")
        return customer_id
    else:
        logger.error(f"❌ Failed to create QuickBooks customer for {client_user.email}")
        return None


def create_quickbooks_invoice(
    invoice_data: Dict[str, Any],
    company_id: str = None,
    access_token: str = None
) -> Optional[Dict[str, Any]]:
    """
    Creates an invoice in QuickBooks using the provided invoice data.

    Args:
        invoice_data: Dictionary containing invoice information formatted for QuickBooks API
        company_id: QuickBooks company ID (defaults to environment variable)
        access_token: QuickBooks access token (defaults to environment variable)

    Returns:
        Response from QuickBooks API or None if request failed
    """
    if not company_id:
        company_id = os.getenv("QUICKBOOKS_COMPANY_ID")
    
    if not access_token:
        access_token = get_valid_access_token()

    if not company_id or not access_token:
        logger.error("Missing QuickBooks credentials (company_id or access_token)")
        return None

    url = f"https://sandbox-quickbooks.api.intuit.com/v3/company/{company_id}/invoice?minorversion=75"

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {access_token}",
    }

    import json
    logger.info(f"Sending QuickBooks API request to: {url}")
    logger.info(f"Payload: {json.dumps(invoice_data, indent=2)}")

    try:
        response = requests.post(url, json=invoice_data, headers=headers, timeout=30)
        
        logger.info(f"QuickBooks API Response Status: {response.status_code}")
        
        if response.status_code in [200, 201]:
            response_data = response.json()
            invoice_id = response_data.get("Invoice", {}).get("Id")
            logger.info(f"✅ Successfully created invoice in QuickBooks (Invoice ID: {invoice_id})")
            return response_data
        
        elif response.status_code == 401:
            logger.error("❌ AUTHENTICATION FAILED - Your QuickBooks access token has EXPIRED!")
            logger.error("Please get a new access token and update your .env file")
            return None
        
        else:
            logger.error(f"❌ Failed to create invoice in QuickBooks: {response.status_code}")
            logger.error(f"Response content: {response.text}")
            return None

    except requests.exceptions.RequestException as e:
        logger.error(f"❌ Failed to create invoice in QuickBooks: {str(e)}")
        logger.error(f"Response content: {getattr(e.response, 'text', 'No response content')}")
        return None
    except Exception as e:
        logger.error(f"❌ Unexpected error when creating invoice in QuickBooks: {str(e)}")
        return None


def format_invoice_for_quickbooks(bill_instance) -> Dict[str, Any]:
    """
    Formats a Django Bill instance to match QuickBooks Invoice API requirements.
    Automatically searches for or creates the customer.

    Args:
        bill_instance: Django Bill model instance

    Returns:
        Dictionary formatted for QuickBooks Invoice API or None if failed
    """
    logger.info(f"📝 Formatting bill {bill_instance.code} for QuickBooks invoice sync")
    
    # Check if client exists
    if not bill_instance.client:
        logger.error(f"❌ No client found for bill {bill_instance.code}")
        return None
    
    # Get or create QuickBooks customer using client's email
    customer_id = get_or_create_quickbooks_customer(bill_instance.client)
    
    if not customer_id:
        logger.error(f"❌ Failed to get or create QuickBooks customer for bill {bill_instance.code}")
        return None

    logger.info(f"✅ Using QuickBooks customer ID {customer_id} for bill {bill_instance.code}")

    # Prepare line items from the bill's line_items JSON
    line_items = []
    
    # Parse line_items if it's a string
    parsed_line_items = bill_instance.line_items
    if isinstance(bill_instance.line_items, str):
        import json
        try:
            parsed_line_items = json.loads(bill_instance.line_items)
        except json.JSONDecodeError:
            logger.error("❌ Could not parse line_items as JSON")
            parsed_line_items = []
    
    # Handle different structures of line_items
    if isinstance(parsed_line_items, list):
        for item in parsed_line_items:
            line_item = _create_line_item(item)
            if line_item:
                line_items.append(line_item)
    
    elif isinstance(parsed_line_items, dict):
        for category, items in parsed_line_items.items():
            if isinstance(items, list):
                for item in items:
                    line_item = _create_line_item(item)
                    if line_item:
                        line_items.append(line_item)

    if not line_items:
        logger.error(f"❌ No line items found for bill {bill_instance.code}")
        return None

    # Build the invoice data structure
    invoice_data = {
        "Line": line_items,
        "CustomerRef": {
            "value": str(customer_id)
        },
        "DocNumber": bill_instance.code,
    }
    
    # Add optional fields
    if bill_instance.due_date:
        invoice_data["DueDate"] = str(bill_instance.due_date)
    
    if bill_instance.total_amount:
        invoice_data["TotalAmt"] = float(bill_instance.total_amount)
    
    # Add notes if exist
    if bill_instance.notes:
        invoice_data["PrivateNote"] = bill_instance.notes[:4000]

    logger.info(f"✅ Formatted invoice data for QuickBooks with {len(line_items)} line items")
    return invoice_data


def _create_line_item(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Create a QuickBooks line item from a bill line item.
    
    Args:
        item: Line item dictionary
        
    Returns:
        Formatted QuickBooks line item or None
    """
    if not isinstance(item, dict):
        return None
    
    # Calculate amount and get quantity/rate
    amount = Decimal("0.00")
    quantity = Decimal("1.00")
    unit_price = Decimal("0.00")
    
    # Try to get amount directly
    if 'amount' in item:
        amount = Decimal(str(item['amount']))
        if 'quantity' in item and item['quantity']:
            quantity = Decimal(str(item['quantity']))
            if quantity > 0:
                unit_price = amount / quantity
    # Calculate from quantity and unit_price
    elif 'quantity' in item and 'unit_price' in item:
        quantity = Decimal(str(item['quantity']))
        unit_price = Decimal(str(item['unit_price']))
        amount = quantity * unit_price
    # Calculate from quantity and rate
    elif 'quantity' in item and 'rate' in item:
        quantity = Decimal(str(item['quantity']))
        unit_price = Decimal(str(item['rate']))
        amount = quantity * unit_price
    # Use total
    elif 'total' in item:
        amount = Decimal(str(item['total']))
    
    if amount == 0:
        logger.warning("⚠️ Line item has zero amount, skipping")
        return None
    
    # Build the line item
    line_item = {
        "DetailType": "SalesItemLineDetail",
        "Amount": float(amount),
        "SalesItemLineDetail": {
            "ItemRef": {
                "value": os.getenv("QUICKBOOKS_DEFAULT_ITEM_ID", "1"),
                "name": os.getenv("QUICKBOOKS_DEFAULT_ITEM_NAME", "Services")
            }
        }
    }
    
    # Add quantity and unit price if available
    if quantity and unit_price:
        line_item["SalesItemLineDetail"]["Qty"] = float(quantity)
        line_item["SalesItemLineDetail"]["UnitPrice"] = float(unit_price)
    
    # Add tax code if item is taxable
    if item.get('is_taxable'):
        line_item["SalesItemLineDetail"]["TaxCodeRef"] = {"value": "TAX"}
    else:
        line_item["SalesItemLineDetail"]["TaxCodeRef"] = {"value": "NON"}
    
    # Add description
    description_fields = ['description', 'product_name', 'name']
    for field in description_fields:
        if item.get(field):
            desc = str(item[field])
            # Add variant/color info
            if item.get('color'):
                desc += f" - {item['color']}"
            elif item.get('variant_label'):
                desc += f" (Size: {item['variant_label']})"
            line_item["Description"] = desc[:4000]
            break
    
    return line_item


def sync_bill_to_quickbooks(bill_instance) -> bool:
    """
    Synchronizes a Django Bill instance to QuickBooks as an Invoice.
    Automatically searches for existing customer by email or creates new one.

    Args:
        bill_instance: Django Bill model instance to sync

    Returns:
        True if sync was successful, False otherwise
    """
    logger.info(f"🚀 Starting QuickBooks invoice sync for bill {bill_instance.code}")
    
    try:
        # Format the invoice data - this will search/create customer automatically
        quickbooks_data = format_invoice_for_quickbooks(bill_instance)
        
        if quickbooks_data is None:
            logger.error(f"❌ Could not format bill {bill_instance.code} for QuickBooks")
            return False
        
        logger.info(f"📤 Sending bill {bill_instance.code} to QuickBooks API")
        
        # Create the invoice in QuickBooks
        response = create_quickbooks_invoice(quickbooks_data)
        
        if response:
            qb_invoice_id = response.get("Invoice", {}).get("Id")
            logger.info(f"✅ Successfully synced bill {bill_instance.code} to QuickBooks (Invoice ID: {qb_invoice_id})")
            return True
        else:
            logger.error(f"❌ Failed to sync bill {bill_instance.code} to QuickBooks")
            return False
            
    except Exception as e:
        logger.error(f"❌ Error syncing bill {bill_instance.code} to QuickBooks: {str(e)}")
        import traceback
        logger.error(traceback.format_exc())
        return False


