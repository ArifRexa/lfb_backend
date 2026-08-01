"""
Service for matching invoice data to Purchase Orders.
Returns form-compatible response for frontend ReceiveShipmentForm.
"""

import re
from difflib import SequenceMatcher
from typing import Optional, Tuple, List

from django.db import transaction

from app.utils import format_money
from purchase_order.models import Order, OrderItem
from ai_agents.schemas.invoice_extraction import ExtractedInvoiceData, InvoiceLineItem
from ai_agents.services.invoice_extractor import InvoiceExtractionService
from purchase_order.schemas.invoice_matching import (
    MatchedItemForForm,
    MatchedVendorService,
    LocationInfo,
    ClientOrderInfo,
    MatchingSummary,
    ConfirmReceiptResponse,
    UpdatedOrderItem,
    InvoiceItemMatch,
    InvoiceServiceMatch,
    InvoiceMetadata,
    InvoiceTotals,
)


def extract_po_code_from_text(value: Optional[str]) -> Optional[int]:
    """
    Extract numeric PO code from various text formats.

    Handles formats like:
    - "12345" (plain number)
    - "PO#12345", "PO# 12345", "PO #12345"
    - "PO: 12345", "PO:12345", "PO 12345"
    - "Purchase Order: 12345", "Purchase Order #12345"
    - "Order #12345", "Order: 12345"
    - "Tracking #12345"
    - "Ref: 12345", "Reference: 12345"

    This is a pure utility function, stateless and reusable across services.
    """
    if not value:
        return None

    value = value.strip()

    patterns = [
        r"^\d+$",
        r"(?:PO|P\.O\.|Purchase\s*Order|Order|Tracking|Ref(?:erence)?)\s*[#:\-\s]*(\d+)(?![A-Za-z])",
        r"#\s*(\d{3,})",
        r":\s*(?P<digits>\d{3,})(?![A-Za-z])",
    ]

    for pattern in patterns:
        match = re.search(pattern, value, re.IGNORECASE)
        if match:
            try:
                num_str = match.group("digits") if "digits" in match.groupdict() else match.group(1)
            except IndexError:
                num_str = match.group(0)
            try:
                return int(num_str)
            except (ValueError, TypeError):
                continue

    return None


def extract_tracking_number_from_text(value: Optional[str]) -> Optional[str]:
    """
    Extract a carrier tracking number from text.

    Patterns:
    - FedEx: 12-22 digits
    - UPS: 1Z followed by 16 alphanumeric characters
    - USPS: 20-22 digits

    Returns the full tracking number string, or None if no match found.
    """
    if not value:
        return None

    tracking_patterns = [
        r"\b1Z[A-Z0-9]{16}\b",
        r"\b\d{22}\b",
        r"\b\d{21}\b",
        r"\b\d{20}\b",
        r"\b\d{19}\b",
        r"\b\d{18}\b",
        r"\b\d{17}\b",
        r"\b\d{16}\b",
        r"\b\d{15}\b",
        r"\b\d{14}\b",
        r"\b\d{13}\b",
        r"\b\d{12}\b",
    ]

    for pattern in tracking_patterns:
        match = re.search(pattern, value)
        if match:
            candidate = match.group(0)
            if candidate.isdigit() and len(candidate) >= 20:
                return candidate
            if candidate.startswith("1Z"):
                return candidate
            if len(candidate) >= 12:
                return candidate

    return None


class InvoiceMatchingService:
    """
    Service for matching extracted invoice data to Purchase Orders.
    Returns response compatible with frontend ReceiveShipmentForm.
    """

    # Configurable thresholds
    MATCH_THRESHOLD_HIGH = 0.85
    MATCH_THRESHOLD_MEDIUM = 0.70
    MATCH_THRESHOLD_LOW = 0.50

    # Size aliases for normalization (e.g., "2XL" = "XXL")
    SIZE_ALIASES = {
        "2xl": "xxl", "2x": "xxl", "xx": "xxl",
        "3xl": "xxxl", "3x": "xxxl", "xxx": "xxxl",
        "4xl": "xxxxl", "4x": "xxxxl", "xxxx": "xxxxl",
        "5xl": "xxxxxl", "5x": "xxxxxl",
    }

    def _normalize_value(self, value: str) -> str:
        """Normalize a value for comparison (lowercase, trim whitespace)."""
        if not value:
            return ""
        return re.sub(r'\s+', ' ', value.strip().lower())

    def _normalize_size(self, size: str) -> str:
        """Normalize size aliases (e.g., '2XL' -> 'xxl')."""
        normalized = size.lower().strip()
        return self.SIZE_ALIASES.get(normalized, normalized)

    def _get_confidence(self, score: float) -> str:
        """Get confidence level from match score."""
        if score >= self.MATCH_THRESHOLD_HIGH:
            return "high"
        elif score >= self.MATCH_THRESHOLD_MEDIUM:
            return "medium"
        return "low"

    def _is_exact_variant_match(self, invoice_value: str, variant_name: str) -> bool:
        """
        Check if invoice variant (size/color) matches variant name exactly.

        Prevents false matches like "L" matching "XL" or "XXL".
        Handles size aliases: "2XL" matches "XXL".
        """
        if not invoice_value or not variant_name:
            return False

        invoice_val = self._normalize_value(invoice_value)
        variant_val = self._normalize_value(variant_name)

        # Direct match
        if invoice_val == variant_val:
            return True

        # Size alias match (2XL = XXL, etc.)
        if self._normalize_size(invoice_val) == self._normalize_size(variant_val):
            return True

        # Word boundary match (but reject if part of larger size like "L" in "XL")
        pattern = r'\b' + re.escape(invoice_val) + r'\b'
        if re.search(pattern, variant_val):
            # Reject if surrounded by size indicators (x, 0-9)
            size_pattern = r'[x0-9]' + re.escape(invoice_val) + r'\b|\b' + re.escape(invoice_val) + r'[x0-9]'
            if re.search(size_pattern, variant_val, re.IGNORECASE):
                return False
            return True

        return False

    def _variant_matches_invoice(self, product, invoice_item: InvoiceLineItem) -> bool:
        """
        Check if a product variant matches the invoice item's size/color.
        Returns True if no variant filtering needed, or if variant matches.
        """
        has_size = bool(invoice_item.size and invoice_item.size.strip())
        has_color = bool(invoice_item.color and invoice_item.color.strip())

        # No variant filtering needed if invoice has no size/color
        if not has_size and not has_color:
            return True

        # Non-variant products always match
        if not product.parent:
            return True

        variant_name = product.name
        size_matches = has_size and self._is_exact_variant_match(invoice_item.size, variant_name)
        color_matches = has_color and self._is_exact_variant_match(invoice_item.color, variant_name)

        # If both present, prioritize size (apparel variants are usually sizes)
        if has_size and has_color:
            return size_matches
        elif has_size:
            return size_matches
        else:
            return color_matches

    def __init__(self):
        self.invoice_extractor = InvoiceExtractionService()

    def extract_and_match_nested(
        self,
        file_object,
        filename: str,
    ) -> dict:
        """
        Extract invoice data and return nested structure matching OrderSerializer format.
        Returns a dict with order data + invoice_match fields nested in items/services.
        """
        from purchase_order.serializers import OrderSerializer
        from pydantic import ValidationError

        # Step 1: Extract invoice data
        try:
            extracted_data = self.invoice_extractor.extract_from_file_object(file_object, filename)
            print(f"Extracted data: {extracted_data}")
        except ValidationError as e:
            # Pydantic validation error - provide detailed feedback
            errors = []
            for error in e.errors():
                field = " -> ".join(str(x) for x in error["loc"])
                msg = error["msg"]
                errors.append(f"{field}: {msg}")
            return {
                "success": False,
                "error": f"Invoice data validation failed. Some fields could not be extracted: {'; '.join(errors[:3])}",
                "validation_errors": errors,
            }
        except Exception as e:
            return {
                "success": False,
                "error": f"Invoice extraction failed: {str(e)}",
            }

        # Step 2: Find Purchase Order
        order, po_error = self._find_purchase_order(extracted_data)
        if po_error:
            return {
                "success": False,
                "error": po_error,
            }

        # Step 3: Match line items
        matched_items, matched_vendor_services, warnings = self._match_and_build_form_items(extracted_data, order)

        # Step 4: Check vendor match
        vendor_warning = self._check_vendor_match(extracted_data, order)
        if vendor_warning:
            warnings.insert(0, vendor_warning)

        # Step 5: Build summary
        matched_count = sum(1 for item in matched_items if item.match_confidence in ["high", "medium"])
        total_product_items = len(matched_items)
        summary = MatchingSummary(
            total_items=total_product_items,
            matched_items=matched_count,
            unmatched_items=total_product_items - matched_count,
            match_rate=f"{(matched_count / total_product_items * 100):.0f}%" if total_product_items else "0%",
        )

        # Step 6: Serialize the order using OrderSerializer
        order_data = OrderSerializer(order).data

        # Step 7: Create lookup maps for invoice match data
        # Map: order_item_id -> InvoiceItemMatch
        item_match_map = {}
        for matched_item in matched_items:
            if matched_item.order_item_id:
                item_match_map[matched_item.order_item_id] = InvoiceItemMatch(
                    match_confidence=matched_item.match_confidence,
                    match_score=matched_item.match_score,
                    invoice_description=matched_item.invoice_description,
                    invoice_color=matched_item.invoice_color,
                    invoice_size=matched_item.invoice_size,
                    invoice_quantity=matched_item.invoice_quantity,
                    invoice_unit_price=matched_item.invoice_unit_price,
                    suggested_receive_quantity=matched_item.adjust_by,
                    product_color=matched_item.product_color,  # Product color from PO item
                    locations=matched_item.locations,  # Include locations for receive shipment form
                )

        # Map: order_vendor_service_id -> InvoiceServiceMatch
        service_match_map = {}
        for matched_service in matched_vendor_services:
            if matched_service.order_vendor_service_id:
                service_match_map[matched_service.order_vendor_service_id] = InvoiceServiceMatch(
                    match_confidence=matched_service.match_confidence,
                    match_score=matched_service.match_score,
                    invoice_description=matched_service.invoice_description,
                    invoice_quantity=matched_service.invoice_quantity,
                    invoice_unit_price=matched_service.invoice_unit_price,
                    invoice_line_total=matched_service.invoice_line_total
                )

        # Step 8: Merge invoice match data into order items
        for item in order_data.get("items", []):
            item_id = item.get("id")
            if item_id in item_match_map:
                item["invoice_match"] = item_match_map[item_id].model_dump(mode="json")
            else:
                # No match found for this item
                item["invoice_match"] = None

        # Step 9: Merge invoice match data into vendor services
        for service in order_data.get("vendor_services", []):
            service_id = service.get("id")
            if service_id in service_match_map:
                service["invoice_match"] = service_match_map[service_id].model_dump(mode="json")
            else:
                # No match found for this service
                service["invoice_match"] = None

        # Step 10: Add invoice metadata with totals
        invoice_totals = InvoiceTotals(
            subtotal=str(extracted_data.totals.subtotal) if extracted_data.totals.subtotal else None,
            tax_rate=str(extracted_data.totals.tax_rate) if extracted_data.totals.tax_rate else None,
            tax_amount=str(extracted_data.totals.tax_amount) if extracted_data.totals.tax_amount else None,
            shipping_cost=str(extracted_data.totals.shipping_cost) if extracted_data.totals.shipping_cost else None,
            discount_amount=str(extracted_data.totals.discount_amount) if extracted_data.totals.discount_amount else None,
            total=str(extracted_data.totals.total) if extracted_data.totals.total else None,
            amount_paid=str(extracted_data.totals.amount_paid) if extracted_data.totals.amount_paid else None,
            balance_due=str(extracted_data.totals.balance_due) if extracted_data.totals.balance_due else None,
        )

        invoice_metadata = InvoiceMetadata(
            invoice_number=extracted_data.metadata.invoice_number,
            invoice_date=(
                str(extracted_data.metadata.invoice_date)
                if extracted_data.metadata.invoice_date
                else None
            ),
            totals=invoice_totals,
            warnings=warnings,
            summary=summary,
        )
        order_data["invoice_metadata"] = invoice_metadata.model_dump(mode="json")
        order_data["success"] = True

        return order_data

    def _extract_po_code(self, value: Optional[str]) -> Optional[int]:
        """
        Extract numeric PO code from various formats.
        Delegates to module-level extract_po_code_from_text utility.
        """
        return extract_po_code_from_text(value)

    def _find_purchase_order(
        self, extracted_data: ExtractedInvoiceData
    ) -> Tuple[Optional[Order], Optional[str]]:
        """
        Find the Purchase Order by po_number, order_number, or tracking_number.

        Tries multiple fields and formats to find the PO code:
        - po_number (primary - customer's PO reference)
        - order_number (fallback - vendor's order number)
        - tracking_number (fallback)
        - work_order_number (fallback)
        """
        metadata = extracted_data.metadata
        searched_values = []

        # List of fields to try, in order of priority
        # po_number is first as it's the customer's actual PO reference
        fields_to_try = [
            ("po_number", getattr(metadata, 'po_number', None)),
            ("order_number", metadata.order_number),
            ("tracking_number", metadata.tracking_number),
            ("work_order_number", metadata.work_order_number),
        ]

        for field_name, field_value in fields_to_try:
            if not field_value:
                continue

            searched_values.append(f"{field_name}='{field_value}'")

            # Extract numeric code from the field
            order_code = self._extract_po_code(field_value)

            if order_code:
                order = (
                    Order.objects.select_related("vendor")
                    .prefetch_related(
                        "items__product__parent",
                        "items__product__inventory_locations__location",
                        "items__client",
                        "items__client_order_item__order"
                    )
                    .filter(code=order_code)
                    .first()
                )
                if order:
                    return order, None

        return None, (
            f"Purchase Order not found. "
            f"Searched for: {', '.join(searched_values) if searched_values else 'no PO/tracking numbers found in invoice'}"
        )

    def _check_vendor_match(self, extracted_data: ExtractedInvoiceData, order: Order) -> Optional[str]:
        """Check if invoice vendor matches PO vendor, return warning if not."""
        if not order.vendor:
            return None

        invoice_vendor = self._normalize_value(extracted_data.vendor.name)
        po_vendor = self._normalize_value(order.vendor.name)
        match_score = SequenceMatcher(None, invoice_vendor, po_vendor).ratio()

        if match_score < self.MATCH_THRESHOLD_HIGH:
            return (
                f"Invoice is from '{extracted_data.vendor.name}' "
                f"but Purchase Order is from '{order.vendor.name}'"
            )
        return None

    def _match_and_build_form_items(
        self, extracted_data: ExtractedInvoiceData, order: Order
    ) -> Tuple[List[MatchedItemForForm], List[MatchedVendorService], List[str]]:
        """
        Match invoice line items to OrderItems and OrderVendorServices.

        Handles client-aware matching:
        - Same product can be ordered for multiple clients
        - Invoice quantity is split across clients based on remaining quantities
        - First client's remaining is filled first, then the next client
        - If no product match, tries to match vendor services
        """
        form_items = []
        matched_vendor_services = []
        warnings = []

        order_items = list(
            order.items.select_related("product__parent", "client", "client_order_item__order")
            .prefetch_related("product__inventory_locations__location")
            .all()
        )

        # Get vendor services from the order
        order_vendor_services = list(
            order.vendor_services.select_related("vendor_service").all()
        )

        for idx, invoice_item in enumerate(extracted_data.line_items):
            # Find ALL matching order items (products)
            matching_items = self._find_all_matching_items(invoice_item, order_items)

            if matching_items:
                # Split invoice quantity across matching items (different clients)
                items_for_invoice_line = self._split_quantity_across_clients(
                    invoice_item, matching_items, idx, warnings
                )
                form_items.extend(items_for_invoice_line)
            else:
                # No product match - try to match vendor service
                vendor_service_match = self._match_vendor_service(invoice_item, order_vendor_services)

                if vendor_service_match:
                    matched_vendor_services.append(vendor_service_match)
                else:
                    # No match found for either product or vendor service
                    warnings.append(
                        f"'{invoice_item.description}' - Could not find matching product or service"
                    )

        return form_items, matched_vendor_services, warnings

    def _match_vendor_service(
        self, invoice_item: InvoiceLineItem, order_vendor_services: list
    ) -> Optional[MatchedVendorService]:
        """
        Try to match an invoice line item to a vendor service.
        """
        if not order_vendor_services:
            return None

        search_terms = invoice_item.description.lower()
        best_match = None
        best_score = 0.0

        for ovs in order_vendor_services:
            vendor_service = ovs.vendor_service
            if not vendor_service:
                continue

            # Try matching against service name and description
            service_name = (vendor_service.name or "").lower()
            service_desc = (vendor_service.description or "").lower()

            # Calculate match score
            name_score = SequenceMatcher(None, search_terms, service_name).ratio()
            desc_score = SequenceMatcher(None, search_terms, service_desc).ratio() if service_desc else 0

            # Also check for token matching
            search_tokens = set(t.strip() for t in search_terms.split() if len(t.strip()) > 2)
            token_score = 0
            if search_tokens:
                token_matches = sum(1 for t in search_tokens if t in service_name or t in service_desc)
                token_score = token_matches / len(search_tokens)

            score = max(name_score, desc_score, token_score)

            if score > best_score and score >= self.MATCH_THRESHOLD_LOW:
                best_score = score
                best_match = ovs

        if best_match:
            vendor_service = best_match.vendor_service
            return MatchedVendorService(
                vendor_service_id=vendor_service.id if vendor_service else None,
                order_vendor_service_id=best_match.id,
                name=vendor_service.name if vendor_service else "",
                description=vendor_service.description if vendor_service else "",
                rate=str(best_match.rate) if best_match.rate else None,
                quantity=best_match.quantity or 0,
                amount=str(best_match.amount) if best_match.amount else None,
                invoice_description=invoice_item.description,
                invoice_quantity=invoice_item.quantity,
                invoice_unit_price=str(invoice_item.unit_price),
                invoice_line_total=str(invoice_item.line_total),
                match_confidence=self._get_confidence(best_score),
                match_score=round(best_score, 2),
            )

        return None

    def _find_all_matching_items(
        self, invoice_item: InvoiceLineItem, order_items: List[OrderItem]
    ) -> List[Tuple[OrderItem, float]]:
        """
        Find ALL order items that match the invoice line item.

        Returns list of (order_item, match_score) tuples for items above threshold.
        Handles client-aware matching where same product can be ordered for multiple clients.
        """
        matching_items = []
        search_terms = self._build_search_terms(invoice_item)

        for order_item in order_items:
            product = order_item.product
            if not product:
                continue

            # Check variant match (size/color)
            if not self._variant_matches_invoice(product, invoice_item):
                continue

            score = self._calculate_match_score(search_terms, product, invoice_item)
            if score >= self.MATCH_THRESHOLD_LOW:
                matching_items.append((order_item, score))

        # Sort by match score descending
        matching_items.sort(key=lambda x: x[1], reverse=True)
        return matching_items

    def _split_quantity_across_clients(
        self,
        invoice_item: InvoiceLineItem,
        matching_items: List[Tuple[OrderItem, float]],
        line_idx: int,
        warnings: List[str],
    ) -> List[MatchedItemForForm]:
        """
        Split invoice quantity across multiple order items (different clients).

        Strategy:
        - Fill each client's remaining quantity in order
        - If invoice qty exceeds total remaining, warn but proceed
        """
        form_items = []
        remaining_invoice_qty = invoice_item.quantity

        for order_item, match_score in matching_items:
            if remaining_invoice_qty <= 0:
                break

            product = order_item.product
            client_remaining = max(0, order_item.quantity - order_item.received_quantity)

            if client_remaining <= 0:
                # This client's order is already fully received
                continue

            # Allocate quantity for this client
            qty_for_this_client = min(remaining_invoice_qty, client_remaining)
            remaining_invoice_qty -= qty_for_this_client
            confidence = self._get_confidence(match_score)

            # Determine product and variant IDs
            if product.parent:
                product_id = product.parent.id
                product_label = product.parent.name
                variant_id = product.id
                variant_label = product.name
            else:
                product_id = product.id
                product_label = product.name
                variant_id = None
                variant_label = ""

            # Build locations from product inventory_locations
            locations = self._build_locations(product)

            # Get client name for display in warnings
            client_name = ""
            if order_item.client:
                client_name = getattr(order_item.client, "name", "") or getattr(order_item.client, "username", "")

            # Build client order info if available (via client_order_item → order)
            client_order_info = None
            client_order_item = order_item.client_order_item
            client_order = client_order_item.order if client_order_item else None
            if client_order:
                client_order_info = ClientOrderInfo(
                    id=client_order.id,
                    code=getattr(client_order, "code", None),
                    project_name=getattr(client_order, "project_name", None),
                    client_name=getattr(client_order, "client_name", None),
                )

            # Get product color from PO item or invoice
            product_color = order_item.color or invoice_item.color or None

            form_items.append(
                MatchedItemForForm(
                    product=product_id,
                    product_label=product_label,
                    variant=variant_id,
                    variant_label=variant_label,
                    product_color=product_color,
                    quantity=order_item.quantity,
                    receive_quantity=order_item.received_quantity,
                    adjust_by=qty_for_this_client,
                    locations=locations,
                    client=order_item.client_id,
                    client_order=client_order_info,
                    match_confidence=confidence,
                    match_score=round(match_score, 2),
                    invoice_description=invoice_item.description,
                    invoice_color=invoice_item.color,
                    invoice_size=invoice_item.size,
                    invoice_quantity=invoice_item.quantity,
                    invoice_unit_price=str(invoice_item.unit_price),
                    order_item_id=order_item.id,
                )
            )

            if confidence == "low":
                client_info = f" for {client_name}" if client_name else ""
                warnings.append(
                    f"'{invoice_item.description}' - Uncertain match ({match_score:.0%}){client_info}"
                )

        return form_items

    def _build_locations(self, product) -> List[LocationInfo]:
        """Build locations list from product inventory_locations."""
        locations = []
        inventory_locations = list(product.inventory_locations.select_related("location").all())

        if inventory_locations:
            for inv_loc in inventory_locations:
                locations.append(
                    LocationInfo(
                        location=str(inv_loc.location.id),
                        location_name=inv_loc.location.name,
                        quantity=inv_loc.quantity,
                        quantity_delta=0,
                        original_quantity=inv_loc.quantity,
                    )
                )
        else:
            locations.append(
                LocationInfo(
                    location="",
                    location_name="",
                    quantity=0,
                    quantity_delta=0,
                    original_quantity=0,
                )
            )

        return locations

    def _find_best_match(
        self, invoice_item: InvoiceLineItem, order_items: List[OrderItem]
    ) -> Optional[Tuple[OrderItem, float]]:
        """Find the best matching OrderItem for an invoice line item."""
        best_score = 0.0
        best_order_item = None
        search_terms = self._build_search_terms(invoice_item)

        for order_item in order_items:
            product = order_item.product
            if not product:
                continue

            # Check variant match (size/color)
            if not self._variant_matches_invoice(product, invoice_item):
                continue

            score = self._calculate_match_score(search_terms, product, invoice_item)
            if score > best_score:
                best_score = score
                best_order_item = order_item

        if best_score >= self.MATCH_THRESHOLD_LOW and best_order_item:
            return best_order_item, best_score

        return None

    def _build_search_terms(self, invoice_item: InvoiceLineItem) -> str:
        """Build a search string from invoice line item."""
        terms = [invoice_item.description]
        if invoice_item.item_number:
            terms.append(invoice_item.item_number)
        if invoice_item.color:
            terms.append(invoice_item.color)
        if invoice_item.size:
            terms.append(invoice_item.size)
        return " ".join(terms).lower()

    def _calculate_match_score(self, search_terms: str, product, invoice_item: InvoiceLineItem) -> float:
        """
        Calculate match score using multiple strategies.

        PRIORITY ORDER:
        1. SKU exact match (highest priority - returns 1.0 immediately)
        2. SKU fuzzy match
        3. Product name similarity
        4. Token-based matching
        5. Parent product name
        6. Color/Size variant matching
        """
        # HIGHEST PRIORITY: SKU exact match - return immediately
        if invoice_item.item_number and product.sku:
            if invoice_item.item_number.lower() == product.sku.lower():
                return 1.0  # Perfect match - return immediately

        scores = []

        # Strategy 1: SKU fuzzy match (if not exact)
        if invoice_item.item_number and product.sku:
            sku_similarity = SequenceMatcher(
                None, invoice_item.item_number.lower(), product.sku.lower()
            ).ratio()
            scores.append(sku_similarity)

        # Strategy 2: Direct name similarity
        name_similarity = SequenceMatcher(None, search_terms, product.name.lower()).ratio()
        scores.append(name_similarity)

        # Strategy 3: Token-based matching
        search_tokens = set(t.strip() for t in search_terms.split() if len(t.strip()) > 2)
        product_name_lower = product.name.lower()

        if search_tokens:
            token_matches = sum(1 for t in search_tokens if t in product_name_lower)
            token_score = token_matches / len(search_tokens)
            scores.append(token_score)

        # Strategy 4: Parent product name
        if product.parent:
            parent_similarity = SequenceMatcher(
                None, search_terms, product.parent.name.lower()
            ).ratio()
            scores.append(parent_similarity)

        # Strategy 5: Color/Size EXACT matching (not substring!)
        # Use exact variant matching to prevent "L" from matching "XL"
        if invoice_item.color or invoice_item.size:
            variant_matches = 0
            variant_count = 0

            if invoice_item.color:
                variant_count += 1
                if self._is_exact_variant_match(invoice_item.color, product.name):
                    variant_matches += 1

            if invoice_item.size:
                variant_count += 1
                if self._is_exact_variant_match(invoice_item.size, product.name):
                    variant_matches += 1

            if variant_count > 0:
                variant_score = variant_matches / variant_count
                scores.append(variant_score)

        return max(scores) if scores else 0.0

    @transaction.atomic
    def confirm_receipt(
        self,
        purchase_order_id: int,
        invoice_number: str,
        items_to_receive: List[dict],
        staff_id: Optional[int] = None,
        notes: Optional[str] = None,
    ) -> ConfirmReceiptResponse:
        """Confirm receipt of items and update received_quantities."""
        try:
            order = Order.objects.prefetch_related("items__product").get(id=purchase_order_id)
        except Order.DoesNotExist:
            return ConfirmReceiptResponse(
                success=False,
                message=f"Purchase Order {purchase_order_id} not found",
            )

        from user.models import User

        staff = None
        if staff_id:
            try:
                staff = User.objects.get(id=staff_id)
            except User.DoesNotExist:
                pass

        updated_items = []
        stock_movements_count = 0

        for item_data in items_to_receive:
            order_item_id = item_data.get("order_item_id")
            quantity = item_data.get("quantity", 0)

            if quantity <= 0:
                continue

            try:
                order_item = order.items.get(id=order_item_id)
            except OrderItem.DoesNotExist:
                continue

            old_received = order_item.received_quantity
            order_item.received_quantity = old_received + quantity
            order_item.save()

            note = f"Invoice #{invoice_number} receipt"
            if notes:
                note = f"{note}: {notes}"

            order_item.receive_item_shipment(staff=staff, note=note)
            stock_movements_count += 1

            updated_items.append(
                UpdatedOrderItem(
                    order_item_id=order_item.id,
                    product_name=order_item.product.name,
                    quantity_received=quantity,
                    new_received_total=order_item.received_quantity,
                    ordered_qty=order_item.quantity,
                    fully_received=order_item.received_quantity >= order_item.quantity,
                )
            )

        order.refresh_from_db()
        fully_received = order.is_order_items_fully_received

        return ConfirmReceiptResponse(
            success=True,
            message=f"Successfully received {len(updated_items)} item(s) from invoice {invoice_number}",
            updated_order_items=updated_items,
            stock_movements_created=stock_movements_count,
            purchase_order_fully_received=fully_received,
        )

    def check_invoice_amount_tolerance(
        self,
        purchase_order: Order,
        invoice_total: float,
    ) -> dict:
        """
        Compare vendor invoice total against PO total and create a Badge.

        Tolerance rules (client spec):
          PO total < $500  → tolerance ±$1.00  → within=Warning badge, outside=Blocking badge
          PO total >= $500 → tolerance ±$5.00  → within=Warning badge, outside=Blocking badge

        Returns a dict with keys: match (bool), difference (Decimal), badge_created (bool).
        """
        from decimal import Decimal
        from django.contrib.contenttypes.models import ContentType
        from ai_agents.models import Badge, BadgeType
        from django.contrib.auth import get_user_model

        User = get_user_model()

        po_total = Decimal(str(purchase_order.total_amount or 0))
        inv_total = Decimal(str(invoice_total))
        difference = abs(po_total - inv_total)

        if po_total < Decimal("500"):
            tolerance = Decimal("1.00")
        else:
            tolerance = Decimal("5.00")

        within_tolerance = difference <= tolerance

        # Resolve badge owner: prefer production manager role, fall back to created_by
        owner = None
        try:
            owner = User.objects.filter(role="production_manager", is_active=True).first()
        except Exception:
            pass
        if not owner:
            owner = purchase_order.created_by

        if not owner:
            # No owner found — skip badge creation
            return {"match": within_tolerance, "difference": difference, "badge_created": False}

        ct = ContentType.objects.get_for_model(purchase_order)
        rule_key = "po_vendor_invoice_amount_mismatch"

        # Resolve any previously open badge for this rule on this PO first
        from django.utils import timezone as tz
        Badge.objects.filter(
            content_type=ct,
            object_id=purchase_order.pk,
            rule_key=rule_key,
            resolved_at__isnull=True,
        ).update(
            resolved_at=tz.now(),
            resolution_method="auto",
            resolution_note="Re-evaluated on new invoice submission.",
        )

        badge_type = BadgeType.WARNING if within_tolerance else BadgeType.BLOCKING
        po_total_display = f"${format_money(po_total)}"
        inv_total_display = f"${format_money(inv_total)}"
        diff_display = f"${format_money(difference)}"

        if within_tolerance:
            description = (
                f"Vendor invoice total ({inv_total_display}) differs from PO total "
                f"({po_total_display}) by {diff_display} — within tolerance. Please review."
            )
        else:
            description = (
                f"Vendor invoice total ({inv_total_display}) differs from PO total "
                f"({po_total_display}) by {diff_display} — outside tolerance (±${tolerance}). "
                "Must be resolved before billing."
            )

        Badge.objects.create(
            badge_type=badge_type,
            content_type=ct,
            object_id=purchase_order.pk,
            description=description,
            rule_key=rule_key,
            owner=owner,
        )

        return {"match": within_tolerance, "difference": difference, "badge_created": True}
