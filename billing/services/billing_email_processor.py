"""
Billing email processor service.
Processes GmailEmail records that contain PDF attachments for billing:
1. Create/update BillingEmail tracking record
2. Get PDF file objects from Assets (already downloaded by email pipeline)
3. Run through InvoiceAggregationService
4. Create draft bills for matched clients
5. Update BillingEmail processing status
"""
from datetime import timedelta
from decimal import Decimal
from typing import Dict, Any, List
import logging

from django.db import transaction
from django.utils import timezone

from billing.services.invoice_aggregation import InvoiceAggregationService
from billing.models import Bill
from billing.constants import BillStatusChoices, BillSourceChoices
from integration.models import BillingEmail, GmailEmail
from integration.models.gmail import ProcessingStatus
from integration.services.gmail_attachment_service import GmailAttachmentService

logger = logging.getLogger(__name__)


class BillingEmailProcessorService:
    """
    Processes a GmailEmail for billing. Creates BillingEmail tracking records
    and generates Bills from matched vendor invoices.

    Usage:
        result = BillingEmailProcessorService().process_email(gmail_email)
    """

    def __init__(self):
        self.aggregation_service = InvoiceAggregationService()

    def process_email(self, gmail_email: GmailEmail) -> Dict[str, Any]:
        """
        Process a GmailEmail for billing. Creates/updates BillingEmail tracking record.

        Args:
            gmail_email: GmailEmail instance with PDF attachments

        Returns:
            Processing result dict
        """
        # 1. Get or create BillingEmail tracking record
        billing_record, created = BillingEmail.objects.get_or_create(
            gmail_email=gmail_email,
            defaults={'processing_status': ProcessingStatus.PROCESSING}
        )
        if not created:
            billing_record.mark_processing()

        try:
            # 2. Get PDF asset IDs from gmail_email.attachments_metadata
            pdf_asset_ids = [
                a['asset_id'] for a in (gmail_email.attachments_metadata or [])
                if a.get('asset_id') and (
                    a.get('mime_type') == 'application/pdf'
                    or a.get('filename', '').lower().endswith('.pdf')
                )
            ]
            if not pdf_asset_ids:
                billing_record.mark_skipped("no_pdf_attachments")
                return {"status": "skipped", "reason": "no_pdf_attachments"}

            # 3. Get file objects from Assets
            pdf_files = GmailAttachmentService.get_pdf_file_objects_from_assets(pdf_asset_ids)

            if not pdf_files:
                billing_record.mark_failed("Failed to get PDF files from assets")
                return {"status": "failed", "error": "Failed to get PDF files from assets"}

            # 4. Run InvoiceAggregationService
            aggregation_result = self.aggregation_service.aggregate_invoices(pdf_files)

            if not aggregation_result.get("clients"):
                billing_record.mark_completed({
                    "status": ProcessingStatus.NO_MATCH,
                    "warnings": aggregation_result.get("warnings", []),
                    "unmatched_items": aggregation_result.get("unmatched_items", []),
                    "summary": aggregation_result.get("summary"),
                })
                logger.warning(
                    f"No PO match for billing email (GmailEmail #{gmail_email.id}: "
                    f"{gmail_email.subject})"
                )
                return {
                    "status": "no_match",
                    "warnings": aggregation_result.get("warnings", []),
                }

            # 5. Create Bills
            bills = self.create_bills_from_aggregation(aggregation_result, billing_record)

            # 6. Mark completed
            billing_record.mark_completed({
                "status": ProcessingStatus.SUCCESS,
                "bills_created": [b.id for b in bills],
                "bill_codes": [b.code for b in bills],
                "summary": aggregation_result.get("summary"),
            })

            logger.info(
                f"Created {len(bills)} bills from GmailEmail #{gmail_email.id}: "
                f"{[b.code for b in bills]}"
            )

            return {
                "status": "success",
                "bills_created": len(bills),
                "bill_ids": [b.id for b in bills],
                "bill_codes": [b.code for b in bills],
            }

        except Exception as e:
            logger.error(
                f"Failed to process billing for GmailEmail #{gmail_email.id}: {e}",
                exc_info=True,
            )
            billing_record.mark_failed(str(e))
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
        - cost = unit_cost * quantity
        - unit_price = unit_cost + markup (based on markup_type)
        - amount = unit_price * quantity
        - item_tax_amount = (amount * tax_rate) / 100 (ALWAYS percentage)
        - subtotal = sum(product amounts) + sum(vendor service amounts)
        - total_amount = subtotal + tax_amount

        Args:
            aggregation_result: Result from InvoiceAggregationService.aggregate_invoices()
            billing_email: BillingEmail instance

        Returns:
            List of created Bill instances
        """
        from library.models import Asset
        from user.models import User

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
                    "markup_type": "amount",
                    "markup_value": Decimal("0"),
                    "tax_type": "percentage",
                    "tax_value": Decimal("0"),
                }

            # Build line_items with proper calculations
            line_items, calculated_totals = self.build_line_items_with_calculations(
                client_data, client_settings
            )

            # Get purchase order IDs
            po_ids = self.extract_purchase_order_ids(client_data)

            # Get subject from linked GmailEmail
            subject = ''
            if billing_email.gmail_email:
                subject = billing_email.gmail_email.subject or ''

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
                notes=f"Auto-generated from email: {subject or 'No subject'}"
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

            # Vendor invoice tolerance check — creates Badge on each linked PO
            if po_ids:
                self._check_invoice_tolerance_for_pos(po_ids, calculated_totals["total_amount"])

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

        Returns:
            {
                "markup_type": "percentage" | "amount",
                "markup_value": Decimal,
                "tax_type": "percentage" | "amount",
                "tax_value": Decimal,
            }
        """
        markup_type = client.service_markup_type or "amount"
        markup_value = Decimal(str(client.service_markup_value or 0))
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
        - If markup_type = "percentage": unit_price = unit_cost + (unit_cost * markup_value / 100)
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
        - If markup_type = "percentage": markup = ((amount - cost_amount) / cost_amount) * 100
        - If markup_type = "amount": markup = amount - cost_amount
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

        Returns:
            Tuple of (line_items dict, calculated_totals dict)
        """
        product_lists = []
        vendor_lists = []

        markup_type = client_settings["markup_type"]
        markup_value = client_settings["markup_value"]
        tax_rate = client_settings["tax_value"]

        products_subtotal = Decimal("0")
        vendor_services_subtotal = Decimal("0")
        total_tax_amount = Decimal("0")

        # Process products from sell_orders
        for so_entry in client_data.get("sell_orders", []):
            for prod_entry in so_entry.get("products", []):
                product = prod_entry["product"]
                invoices = prod_entry.get("invoices", [])
                sell_order_item = prod_entry.get("sell_order_item") or {}

                quantity = sell_order_item.get("quantity", 0)
                if quantity <= 0:
                    continue

                # Get unit_cost with priority chain
                unit_cost = Decimal("0")
                if invoices:
                    invoice = invoices[0]
                    if invoice.get("line_item", {}).get("unit_price"):
                        unit_cost = Decimal(str(invoice["line_item"]["unit_price"]))
                    elif invoice.get("purchase_order", {}).get("purchase_order_item", {}).get("unit_cost"):
                        unit_cost = Decimal(str(invoice["purchase_order"]["purchase_order_item"]["unit_cost"]))
                    elif sell_order_item.get("unit_cost"):
                        unit_cost = Decimal(str(sell_order_item["unit_cost"]))
                    elif product.get("unit_cost"):
                        unit_cost = Decimal(str(product["unit_cost"]))
                    elif product.get("unit_price"):
                        unit_cost = Decimal(str(product["unit_price"]))
                elif sell_order_item.get("unit_cost"):
                    unit_cost = Decimal(str(sell_order_item["unit_cost"]))
                elif product.get("unit_cost"):
                    unit_cost = Decimal(str(product["unit_cost"]))
                elif product.get("unit_price"):
                    unit_cost = Decimal(str(product["unit_price"]))

                cost = unit_cost * Decimal(str(quantity))
                unit_price = self.calculate_unit_price(unit_cost, markup_type, markup_value)
                amount = unit_price * Decimal(str(quantity))
                item_tax_amount = (amount * tax_rate / Decimal("100")).quantize(Decimal("0.001"))

                products_subtotal += amount
                total_tax_amount += item_tax_amount

                variant_id = None
                variant_label = None
                product_id = product["id"]
                product_name = product.get("name", "")

                if product.get("is_variant") and product.get("parent"):
                    variant_id = product["id"]
                    product_id = product["parent"].get("id", product["id"])
                    product_name = product["parent"].get("name", product.get("name", ""))
                    name_parts = product.get("name", "").split()
                    if name_parts:
                        variant_label = name_parts[-1]

                markup = self.calculate_markup(cost, amount, markup_type)

                product_lists.append({
                    "cost": float(cost.quantize(Decimal("0.001"))),
                    "color": product.get("color"),
                    "amount": float(amount.quantize(Decimal("0.001"))),
                    "markup": float(markup.quantize(Decimal("0.001"))),
                    "quantity": quantity,
                    "tax_rate": float(tax_rate),
                    "unit_cost": float(unit_cost.quantize(Decimal("0.001"))),
                    "product_id": product_id,
                    "tax_amount": float(item_tax_amount),
                    "unit_price": float(unit_price.quantize(Decimal("0.001"))),
                    "variant_id": variant_id,
                    "markup_type": markup_type,
                    "product_name": product_name,
                    "variant_label": variant_label,
                })

        # Process vendor services
        for service in client_data.get("vendor_services", []):
            service_amount = Decimal(str(service["totals"]["cost"]))
            vendor_services_subtotal += service_amount

            vendor_lists.append({
                "name": service["service"].get("name", ""),
                "amount": float(service_amount.quantize(Decimal("0.001"))),
                "vendor_id": service["service"].get("id"),
            })

        subtotal = (products_subtotal + vendor_services_subtotal).quantize(Decimal("0.001"))
        total_tax_amount = total_tax_amount.quantize(Decimal("0.001"))
        total_amount = (subtotal + total_tax_amount).quantize(Decimal("0.001"))

        line_items = {
            "product_lists": product_lists,
            "vendor_lists": vendor_lists,
        }

        calculated_totals = {
            "products_subtotal": products_subtotal.quantize(Decimal("0.001")),
            "vendor_services_subtotal": vendor_services_subtotal.quantize(Decimal("0.001")),
            "subtotal": subtotal,
            "tax_amount": total_tax_amount,
            "total_amount": total_amount,
        }

        return line_items, calculated_totals

    def extract_purchase_order_ids(self, client_data: Dict[str, Any]) -> List[int]:
        """Extract unique purchase order IDs from client data."""
        po_ids = set()

        for so_entry in client_data.get("sell_orders", []):
            for prod_entry in so_entry.get("products", []):
                for invoice in prod_entry.get("invoices", []):
                    po = invoice.get("purchase_order", {})
                    if po.get("id"):
                        po_ids.add(po["id"])

        return list(po_ids)

    def _check_invoice_tolerance_for_pos(self, po_ids: List[int], invoice_total) -> None:
        """
        Run vendor invoice amount tolerance check against each linked PO.
        Creates a Warning or Blocking Badge on the PO if totals don't match.

        Tolerance: PO total < $500 → ±$1.00, PO total >= $500 → ±$5.00
        """
        from purchase_order.models import Order as PurchaseOrder
        from purchase_order.services.invoice_matching import InvoiceMatchingService

        checker = InvoiceMatchingService()
        for po in PurchaseOrder.objects.filter(id__in=po_ids):
            try:
                result = checker.check_invoice_amount_tolerance(po, invoice_total)
                if result["badge_created"]:
                    logger.info(
                        "Invoice tolerance badge created for PO %s — difference: %s, match: %s",
                        po.code, result["difference"], result["match"],
                    )
            except Exception:
                logger.exception("Failed invoice tolerance check for PO %s", po.pk)
