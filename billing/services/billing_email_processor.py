"""
Billing email processor service.
Orchestrates the complete flow of processing billing emails:
1. Fetch new emails with PDF attachments
2. Download and save attachments
3. Run through InvoiceAggregationService
4. Create draft bills for matched clients
5. Track processing status in BillingEmail model
"""
import io
from datetime import timedelta
from decimal import Decimal
from typing import Dict, Any, List, Optional
import httpx
import logging

from django.db import transaction
from django.utils import timezone
from asgiref.sync import sync_to_async

from billing.services.invoice_aggregation import InvoiceAggregationService
from billing.models import Bill
from billing.constants import BillStatusChoices, BillSourceChoices
from integration.models import GmailAccount, BillingEmail
from integration.services.gmail_oauth import GmailOAuthService
from integration.services.gmail_attachment_service import GmailAttachmentService
from integration.services.gmail_message_fetcher import GmailMessageFetcherService

logger = logging.getLogger(__name__)


class BillingEmailProcessorService:
    """
    Orchestrates the complete billing email processing flow.

    Usage:
        # Process all billing accounts
        result = await BillingEmailProcessorService().process_all_billing_accounts()

        # Process single account
        result = await BillingEmailProcessorService().process_billing_emails(account_id)
    """

    # Gmail API endpoint
    MESSAGES_LIST_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"

    def __init__(self):
        self.attachment_service = GmailAttachmentService()
        self.aggregation_service = InvoiceAggregationService()

    async def process_all_billing_accounts(self) -> Dict[str, Any]:
        """
        Process billing emails for all billing accounts.

        Returns:
            Summary of processing across all accounts
        """
        @sync_to_async
        def get_billing_accounts():
            return list(GmailAccount.objects.filter(
                is_billing_account=True,
                is_active=True
            ))

        accounts = await get_billing_accounts()

        results = {
            "accounts_processed": 0,
            "total_emails_processed": 0,
            "total_bills_created": 0,
            "errors": [],
        }

        for account in accounts:
            try:
                account_result = await self.process_billing_emails(account)
                results["accounts_processed"] += 1
                results["total_emails_processed"] += account_result.get("emails_processed", 0)
                results["total_bills_created"] += account_result.get("bills_created", 0)
            except Exception as e:
                logger.error(f"Failed to process billing account {account.email_address}: {e}")
                results["errors"].append({
                    "account": account.email_address,
                    "error": str(e)
                })

        return results

    async def process_billing_emails(self, gmail_account: GmailAccount) -> Dict[str, Any]:
        """
        Process billing emails for a single account.

        Args:
            gmail_account: GmailAccount instance with is_billing_account=True

        Returns:
            Processing result summary
        """
        result = {
            "account": gmail_account.email_address,
            "emails_processed": 0,
            "bills_created": 0,
            "warnings": [],
            "errors": [],
        }

        try:
            # Fetch new emails with PDF attachments
            emails = await self.fetch_new_billing_emails(gmail_account)
            logger.info(
                f"Found {len(emails)} new emails with PDF attachments "
                f"for {gmail_account.email_address}"
            )

            for email_data in emails:
                try:
                    email_result = await self.process_single_email(gmail_account, email_data)
                    result["emails_processed"] += 1

                    if email_result.get("status") == "success":
                        result["bills_created"] += email_result.get("bills_created", 0)

                    if email_result.get("warnings"):
                        result["warnings"].extend(email_result["warnings"])

                except Exception as e:
                    logger.error(
                        f"Failed to process email {email_data.get('id')}: {e}",
                        exc_info=True
                    )
                    result["errors"].append({
                        "message_id": email_data.get("id"),
                        "error": str(e)
                    })

        except Exception as e:
            logger.error(
                f"Failed to fetch billing emails for {gmail_account.email_address}: {e}",
                exc_info=True
            )
            result["errors"].append({"error": str(e)})

        return result

    async def fetch_new_billing_emails(
        self,
        gmail_account: GmailAccount,
        hours_lookback: int = 24
    ) -> List[Dict[str, Any]]:
        """
        Fetch new emails with PDF attachments from the last N hours.

        Args:
            gmail_account: GmailAccount instance
            hours_lookback: How many hours back to search (default 24)

        Returns:
            List of email data dictionaries
        """
        access_token = await GmailOAuthService.get_valid_access_token(gmail_account)

        # Build query: emails with PDF attachments from last N hours
        after_date = (timezone.now() - timedelta(hours=hours_lookback)).strftime('%Y/%m/%d')
        query = f"has:attachment filename:pdf after:{after_date}"

        emails = []
        page_token = None

        async with httpx.AsyncClient() as client:
            while True:
                params = {
                    "q": query,
                    "maxResults": 50,
                }
                if page_token:
                    params["pageToken"] = page_token

                response = await client.get(
                    self.MESSAGES_LIST_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    params=params,
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

                message_list = data.get("messages", [])
                if not message_list:
                    break

                # Check each message against BillingEmail to avoid reprocessing
                for msg in message_list:
                    message_id = msg.get("id")

                    # Check if already processed
                    @sync_to_async
                    def check_exists():
                        return BillingEmail.objects.filter(
                            gmail_account=gmail_account,
                            message_id=message_id
                        ).exists()

                    if await check_exists():
                        continue

                    # Fetch full message
                    email_data = await GmailMessageFetcherService.fetch_single_email(
                        access_token, message_id
                    )
                    if email_data:
                        emails.append(email_data)

                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        logger.info(f"Found {len(emails)} new billing emails")
        return emails

    async def process_single_email(
        self,
        gmail_account: GmailAccount,
        email_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Process a single billing email.

        Args:
            gmail_account: GmailAccount instance
            email_data: Raw email data from Gmail API

        Returns:
            Processing result
        """
        message_id = email_data.get("id")
        parsed_data = GmailMessageFetcherService.parse_email_data(email_data)

        # 1. Check if already processed (double-check)
        @sync_to_async
        def check_exists():
            return BillingEmail.objects.filter(
                gmail_account=gmail_account,
                message_id=message_id
            ).exists()

        if await check_exists():
            return {"status": "skipped", "reason": "already_processed"}

        # 2. Get attachment metadata
        attachments = await GmailAttachmentService.get_attachment_metadata(
            gmail_account, message_id
        )

        pdf_attachments = [
            a for a in attachments
            if a.get("mime_type") == "application/pdf"
            or a.get("filename", "").lower().endswith(".pdf")
        ]

        if not pdf_attachments:
            # Create BillingEmail record but skip processing
            @sync_to_async
            def create_skipped_record():
                billing_email = BillingEmail.objects.create(
                    gmail_account=gmail_account,
                    message_id=message_id,
                    thread_id=parsed_data.get("thread_id"),
                    sender_email=parsed_data.get("sender_email", ""),
                    sender_name=parsed_data.get("sender_name"),
                    subject=parsed_data.get("subject"),
                    received_at=parsed_data.get("received_at") or timezone.now(),
                    attachments=attachments,
                    raw_headers=parsed_data.get("raw_headers", {}),
                )
                billing_email.mark_skipped("no_pdf_attachments")
                return billing_email

            await create_skipped_record()
            return {"status": "skipped", "reason": "no_pdf_attachments"}

        # 3. Download and save PDF attachments to Asset library
        saved_attachments = await GmailAttachmentService.download_and_save_attachments(
            gmail_account, message_id, pdf_attachments
        )

        # 4. Create BillingEmail record
        @sync_to_async
        def create_billing_email():
            return BillingEmail.objects.create(
                gmail_account=gmail_account,
                message_id=message_id,
                thread_id=parsed_data.get("thread_id"),
                sender_email=parsed_data.get("sender_email", ""),
                sender_name=parsed_data.get("sender_name"),
                subject=parsed_data.get("subject"),
                received_at=parsed_data.get("received_at") or timezone.now(),
                attachments=saved_attachments,
                raw_headers=parsed_data.get("raw_headers", {}),
                processing_status=BillingEmail.PROCESSING,
            )

        billing_email = await create_billing_email()

        try:
            # 5. Get file objects for InvoiceAggregationService
            asset_ids = [a.get("asset_id") for a in saved_attachments if a.get("asset_id")]

            @sync_to_async
            def get_file_objects():
                return GmailAttachmentService.get_pdf_file_objects_from_assets(asset_ids)

            pdf_files = await get_file_objects()

            if not pdf_files:
                @sync_to_async
                def mark_failed_no_files():
                    billing_email.mark_failed("Failed to get PDF files from assets")

                await mark_failed_no_files()
                return {"status": "failed", "error": "Failed to get PDF files"}

            # 6. Run through InvoiceAggregationService
            @sync_to_async
            def run_aggregation():
                return self.aggregation_service.aggregate_invoices(pdf_files)

            aggregation_result = await run_aggregation()

            if not aggregation_result.get("clients"):
                # No clients matched - log warning, don't create bills
                @sync_to_async
                def mark_no_match():
                    billing_email.mark_completed({
                        "status": "no_match",
                        "warnings": aggregation_result.get("warnings", []),
                        "unmatched_items": aggregation_result.get("unmatched_items", []),
                        "summary": aggregation_result.get("summary"),
                    })

                await mark_no_match()

                logger.warning(
                    f"No PO match for billing email {message_id} "
                    f"({parsed_data.get('subject')})"
                )
                return {
                    "status": "no_match",
                    "warnings": aggregation_result.get("warnings", []),
                }

            # 7. Create draft bills
            @sync_to_async
            def create_bills():
                return self.create_bills_from_aggregation(aggregation_result, billing_email)

            bills = await create_bills()

            # 8. Mark as completed
            @sync_to_async
            def mark_completed():
                billing_email.mark_completed({
                    "status": "success",
                    "bills_created": [b.id for b in bills],
                    "bill_codes": [b.code for b in bills],
                    "summary": aggregation_result.get("summary"),
                })

            await mark_completed()

            logger.info(
                f"Created {len(bills)} bills from email {message_id}: "
                f"{[b.code for b in bills]}"
            )

            return {
                "status": "success",
                "bills_created": len(bills),
                "bill_ids": [b.id for b in bills],
                "bill_codes": [b.code for b in bills],
            }

        except Exception as e:
            logger.error(f"Failed to process billing email {message_id}: {e}", exc_info=True)

            @sync_to_async
            def mark_failed():
                billing_email.mark_failed(str(e))

            await mark_failed()
            raise

    @transaction.atomic
    def create_bills_from_aggregation(
        self,
        aggregation_result: Dict[str, Any],
        billing_email: BillingEmail
    ) -> List[Bill]:
        """
        Create Bill records from aggregation service output.

        Follows the billing calculation formulas (same as frontend):
        - cost = unit_cost × quantity
        - unit_price = unit_cost + markup (based on markup_type)
        - amount = unit_price × quantity
        - item_tax_amount = (amount × tax_rate) / 100 (ALWAYS percentage)
        - subtotal = Σ(product amounts) + Σ(vendor service amounts)
        - total_amount = subtotal + tax_amount

        Args:
            aggregation_result: Result from InvoiceAggregationService.aggregate_invoices()
            billing_email: BillingEmail instance

        Returns:
            List of created Bill instances
        """
        from library.models import Asset
        from user.models import User  # Client is a User with role=CLIENT

        created_bills = []

        for client_data in aggregation_result.get("clients", []):
            client_id = client_data["client"]["id"]

            # Get client (User) for markup and tax settings
            try:
                client = User.objects.get(id=client_id)
                client_settings = self.get_client_billing_settings(client)
            except User.DoesNotExist:
                logger.warning(f"Client (User) {client_id} not found, using default settings")
                client_settings = {
                    "markup_type": "amount",  # Default per User model
                    "markup_value": Decimal("0"),
                    "tax_type": "percentage",  # Default per User model
                    "tax_value": Decimal("0"),
                }

            # Build line_items with proper calculations
            line_items, calculated_totals = self.build_line_items_with_calculations(
                client_data, client_settings
            )

            # Get purchase order IDs
            po_ids = self.extract_purchase_order_ids(client_data)

            # Create bill with properly calculated values
            bill = Bill.objects.create(
                client_id=client_id,
                line_items=line_items,
                subtotal=calculated_totals["subtotal"],
                tax_type=client_settings["tax_type"],
                tax_rate=float(client_settings["tax_value"]),
                tax_amount=calculated_totals["tax_amount"],
                total_amount=calculated_totals["total_amount"],
                status=BillStatusChoices.DRAFT,
                due_date=timezone.now() + timedelta(days=15),
                source=BillSourceChoices.EMAIL,
                billing_email=billing_email,
                notes=f"Auto-generated from email: {billing_email.subject or 'No subject'}"
            )

            # Link purchase orders
            if po_ids:
                from purchase_order.models import Order as PurchaseOrder
                pos = PurchaseOrder.objects.filter(id__in=po_ids)
                bill.purchase_orders.set(pos)

            # Link vendor invoice assets
            for asset_id in billing_email.get_asset_ids():
                try:
                    asset = Asset.objects.get(id=asset_id)
                    bill.attach_vendor_invoice(asset)
                except Asset.DoesNotExist:
                    logger.warning(f"Asset {asset_id} not found when linking to bill")

            created_bills.append(bill)
            logger.info(
                f"Created draft bill {bill.code} for client {client_id} "
                f"(subtotal: {calculated_totals['subtotal']}, "
                f"tax: {calculated_totals['tax_amount']}, "
                f"total: {calculated_totals['total_amount']})"
            )

        return created_bills

    def get_client_billing_settings(self, client) -> Dict[str, Any]:
        """
        Get client's markup and tax settings for bill calculation.

        The client is a User model with role=CLIENT. Settings come from:
        - service_markup_type: "percentage" or "amount" (default: "amount")
        - service_markup_value: Decimal value for markup
        - tax_type: "percentage" or "amount" (for reference only)
        - tax_value: Decimal value for tax rate (always used as percentage for item tax)

        Returns:
            {
                "markup_type": "percentage" | "amount",
                "markup_value": Decimal,
                "tax_type": "percentage" | "amount",
                "tax_value": Decimal,  # Used as percentage for item tax calculation
            }
        """
        # Get markup settings from User (client)
        # User model has: service_markup_type (default "amount"), service_markup_value
        markup_type = client.service_markup_type or "amount"
        markup_value = Decimal(str(client.service_markup_value or 0))

        # Get tax settings from User (client)
        # User model has: tax_type (default "percentage"), tax_value
        # Note: Item tax is ALWAYS calculated as percentage per frontend logic
        tax_type = client.tax_type or "percentage"
        tax_value = Decimal(str(client.tax_value or 0))

        return {
            "markup_type": markup_type,
            "markup_value": markup_value,
            "tax_type": tax_type,
            "tax_value": tax_value,
        }

    def calculate_unit_price(
        self,
        unit_cost: Decimal,
        markup_type: str,
        markup_value: Decimal
    ) -> Decimal:
        """
        Calculate unit price (sales price) based on markup settings.

        Formulas:
        - If markup_type = "amount": unit_price = unit_cost + markup_value
        - If markup_type = "percentage": unit_price = unit_cost + (unit_cost × markup_value / 100)

        Args:
            unit_cost: Cost price per unit
            markup_type: "percentage" or "amount"
            markup_value: Markup value

        Returns:
            Calculated unit price
        """
        if unit_cost <= 0:
            return unit_cost

        if markup_type == "amount":
            return unit_cost + markup_value
        else:  # percentage
            if markup_value > 0:
                return unit_cost + (unit_cost * markup_value / Decimal("100"))
            return unit_cost

    def calculate_markup(
        self,
        cost_amount: Decimal,
        amount: Decimal,
        markup_type: str
    ) -> Decimal:
        """
        Calculate markup value from cost and sales amount.

        Formulas:
        - If markup_type = "percentage": markup = ((amount - cost_amount) / cost_amount) × 100
        - If markup_type = "amount": markup = amount - cost_amount

        Args:
            cost_amount: Total cost (unit_cost × quantity)
            amount: Line total (unit_price × quantity)
            markup_type: "percentage" or "amount"

        Returns:
            Calculated markup value
        """
        if cost_amount <= 0:
            return Decimal("0")

        if markup_type == "percentage":
            return ((amount - cost_amount) / cost_amount) * Decimal("100")
        else:  # amount
            return amount - cost_amount

    def build_line_items_with_calculations(
        self,
        client_data: Dict[str, Any],
        client_settings: Dict[str, Any]
    ) -> tuple[Dict[str, Any], Dict[str, Decimal]]:
        """
        Build line_items with proper calculations following billing formulas.

        BILLING CALCULATION FORMULAS (identical to frontend):
        - cost = unit_cost × quantity (total cost)
        - unit_price = unit_cost + markup (based on markup_type)
          - If markup_type = "amount": unit_price = unit_cost + service_markup_value
          - If markup_type = "percentage": unit_price = unit_cost + (unit_cost × service_markup_value / 100)
        - amount = unit_price × quantity (line total)
        - item_tax_amount = ROUND((amount × tax_rate) / 100, 2) - ALWAYS percentage!
        - markup = calculated from cost and amount (for display)

        Output format matches frontend Bill payload EXACTLY:
        {
            "product_lists": [
                {
                    "cost": 90.15,           # unit_cost × quantity
                    "color": "White",        # Product color
                    "amount": 99.17,         # unit_price × quantity (line total)
                    "markup": 0,             # Calculated markup value
                    "quantity": 5,           # Item quantity
                    "tax_rate": 10,          # Tax rate (percentage) from client.tax_value
                    "unit_cost": 18.03,      # Cost price per unit
                    "product_id": 2007,      # Parent product ID
                    "tax_amount": 9.92,      # ROUND((amount × tax_rate) / 100, 2)
                    "unit_price": 19.83,     # Sales price per unit (with markup)
                    "variant_id": 83881,     # Variant ID or null
                    "markup_type": "percentage",  # From client settings
                    "product_name": "Product Name",
                    "variant_label": "XL"    # Variant label or null
                }
            ],
            "vendor_lists": [
                {
                    "name": "screen printing",
                    "amount": 100,
                    "vendor_id": 1
                }
            ]
        }

        Returns:
            Tuple of (line_items dict, calculated_totals dict)
        """
        # print("-"*100)
        # print(f"Building line items for client {client_data} \n with settings: {client_settings}")
        product_lists = []
        vendor_lists = []

        # Get client settings from User model
        markup_type = client_settings["markup_type"]  # "percentage" or "amount"
        markup_value = client_settings["markup_value"]  # service_markup_value
        # tax_value is ALWAYS used as percentage for item tax calculation
        tax_rate = client_settings["tax_value"]

        # Track totals
        products_subtotal = Decimal("0")
        vendor_services_subtotal = Decimal("0")
        total_tax_amount = Decimal("0")

        # Process products from sell_orders
        for so_entry in client_data.get("sell_orders", []):
            for prod_entry in so_entry.get("products", []):
                product = prod_entry["product"]
                invoices = prod_entry.get("invoices", [])
                sell_order_item = prod_entry.get("sell_order_item") or {}

                # Get quantity from sell_order_item (what client ordered)
                quantity = sell_order_item.get("quantity", 0)
                if quantity <= 0:
                    continue

                # Get unit_cost with priority:
                # 1. invoice line_item.unit_price
                # 2. purchase_order_item.unit_cost
                # 3. sell_order_item.unit_cost
                # 4. product.unit_cost
                # 5. product.unit_price
                unit_cost = Decimal("0")
                if invoices:
                    invoice = invoices[0]
                    # Priority 1: invoice line_item.unit_price
                    if invoice.get("line_item", {}).get("unit_price"):
                        unit_cost = Decimal(str(invoice["line_item"]["unit_price"]))
                    # Priority 2: purchase_order_item.unit_cost
                    elif invoice.get("purchase_order", {}).get("purchase_order_item", {}).get("unit_cost"):
                        unit_cost = Decimal(str(invoice["purchase_order"]["purchase_order_item"]["unit_cost"]))
                    # Priority 3: sell_order_item.unit_cost
                    elif sell_order_item.get("unit_cost"):
                        unit_cost = Decimal(str(sell_order_item["unit_cost"]))
                    # Priority 4: product.unit_cost
                    elif product.get("unit_cost"):
                        unit_cost = Decimal(str(product["unit_cost"]))
                    # Priority 5: product.unit_price
                    elif product.get("unit_price"):
                        unit_cost = Decimal(str(product["unit_price"]))
                elif sell_order_item.get("unit_cost"):
                    unit_cost = Decimal(str(sell_order_item["unit_cost"]))
                elif product.get("unit_cost"):
                    unit_cost = Decimal(str(product["unit_cost"]))
                elif product.get("unit_price"):
                    unit_cost = Decimal(str(product["unit_price"]))

                # Calculate cost = unit_cost × quantity
                cost = unit_cost * Decimal(str(quantity))

                # Calculate unit_price using markup
                # Formula depends on markup_type:
                # - "amount": unit_price = unit_cost + service_markup_value
                # - "percentage": unit_price = unit_cost + (unit_cost × service_markup_value / 100)
                unit_price = self.calculate_unit_price(unit_cost, markup_type, markup_value)

                # Calculate amount = unit_price × quantity (line total)
                amount = unit_price * Decimal(str(quantity))

                # Calculate item tax = ROUND((amount × tax_rate) / 100, 2)
                # Item tax is ALWAYS calculated as percentage per frontend logic
                item_tax_amount = (amount * tax_rate / Decimal("100")).quantize(Decimal("0.01"))

                # Update totals
                products_subtotal += amount
                total_tax_amount += item_tax_amount

                # Get variant info and product details
                variant_id = None
                variant_label = None
                product_id = product["id"]
                product_name = product.get("name", "")

                if product.get("is_variant") and product.get("parent"):
                    variant_id = product["id"]
                    product_id = product["parent"].get("id", product["id"])
                    product_name = product["parent"].get("name", product.get("name", ""))
                    # Extract variant label from name (e.g., "Product Name XL" -> "XL")
                    name_parts = product.get("name", "").split()
                    if name_parts:
                        variant_label = name_parts[-1]

                # Calculate markup from cost and amount for display
                # Formula depends on markup_type:
                # - percentage: ((amount - cost) / cost) × 100
                # - amount: amount - cost
                markup = self.calculate_markup(cost, amount, markup_type)

                # Build product item matching frontend structure exactly
                product_lists.append({
                    "cost": float(cost.quantize(Decimal("0.01"))),
                    "color": product.get("color"),
                    "amount": float(amount.quantize(Decimal("0.01"))),
                    "markup": float(markup.quantize(Decimal("0.01"))),
                    "quantity": quantity,
                    "tax_rate": float(tax_rate),
                    "unit_cost": float(unit_cost.quantize(Decimal("0.01"))),
                    "product_id": product_id,
                    "tax_amount": float(item_tax_amount),
                    "unit_price": float(unit_price.quantize(Decimal("0.01"))),
                    "variant_id": variant_id,
                    "markup_type": markup_type,
                    "product_name": product_name,
                    "variant_label": variant_label,
                })

        # Process vendor services
        for service in client_data.get("vendor_services", []):
            service_amount = Decimal(str(service["totals"]["cost"]))
            vendor_services_subtotal += service_amount

            # Build vendor item matching frontend structure exactly
            vendor_lists.append({
                "name": service["service"].get("name", ""),
                "amount": float(service_amount.quantize(Decimal("0.01"))),
                "vendor_id": service["service"].get("id"),
            })

        # Calculate final totals per frontend formula:
        # subtotal = products_subtotal + vendor_services_subtotal
        subtotal = (products_subtotal + vendor_services_subtotal).quantize(Decimal("0.01"))

        # total_amount = ROUND(total_item_tax + subtotal, 2)
        total_tax_amount = total_tax_amount.quantize(Decimal("0.01"))
        total_amount = (subtotal + total_tax_amount).quantize(Decimal("0.01"))

        line_items = {
            "product_lists": product_lists,
            "vendor_lists": vendor_lists,
        }

        calculated_totals = {
            "products_subtotal": products_subtotal.quantize(Decimal("0.01")),
            "vendor_services_subtotal": vendor_services_subtotal.quantize(Decimal("0.01")),
            "subtotal": subtotal,
            "tax_amount": total_tax_amount,
            "total_amount": total_amount,
        }

        # print("-"*100)
        # print(f"Line items: {line_items}")
        # print(f"Calculated totals: {calculated_totals}")

        return line_items, calculated_totals

    def extract_purchase_order_ids(self, client_data: Dict[str, Any]) -> List[int]:
        """
        Extract unique purchase order IDs from client data.
        """
        po_ids = set()

        for so_entry in client_data.get("sell_orders", []):
            for prod_entry in so_entry.get("products", []):
                for invoice in prod_entry.get("invoices", []):
                    po = invoice.get("purchase_order", {})
                    if po.get("id"):
                        po_ids.add(po["id"])

        return list(po_ids)
