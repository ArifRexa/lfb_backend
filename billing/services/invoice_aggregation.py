"""
Invoice aggregation service for client billing.

FLOW:
=====
1. Upload multiple vendor invoices (PDF or images: PNG, JPG, JPEG, WebP, GIF, BMP)
2. Extract data from each file using AI (GPT-4o-mini vision)
3. Find Purchase Order for each invoice by PO#, order#, or tracking#
4. Match invoice line items to PO items using:
   - SKU exact match (highest priority)
   - SKU fuzzy match
   - Product name similarity
   - Color/Size variant matching
5. Back-track from PO Item → Sell Order → Client
6. Aggregate results grouped by Client

BACK-TRACKING PATH:
==================
Invoice Line Item
    ↓ (match by SKU/name/color/size)
PurchaseOrderItem (purchase_order.OrderItem)
    ↓ (.client_order_item)
ClientOrderItem (client.OrderItem)
    ↓ (.order)
SellOrder (client.Order)
    ↓ (.client)
ClientUser

Fallback: If client_order_item is null, use PurchaseOrderItem.client directly.
"""

import re
from collections import defaultdict
from copy import deepcopy
from difflib import SequenceMatcher
from typing import Optional
from decimal import Decimal

from ai_agents.services.invoice_extractor import InvoiceExtractionService
from ai_agents.schemas.invoice_extraction import ExtractedInvoiceData, InvoiceLineItem
from purchase_order.models import Order as PurchaseOrder, OrderItem, OrderVendorService


class InvoiceAggregationService:
    """
    Aggregates multiple vendor invoices and groups by client for billing.

    MATCHING PRIORITY:
    1. SKU exact match → return immediately (score = 1.0)
    2. SKU fuzzy match (SequenceMatcher)
    3. Product name similarity (SequenceMatcher)
    4. Parent product name (for variants)
    5. Color/Size boost (+0.2 each for variant matches)

    Minimum threshold: 0.5
    """

    MATCH_THRESHOLD = 0.5
    MATCH_THRESHOLD_HIGH = 0.85
    MATCH_THRESHOLD_MEDIUM = 0.70

    # Size aliases for normalization (e.g., "2XL" = "XXL")
    SIZE_ALIASES = {
        "2xl": "xxl", "2x": "xxl", "xx": "xxl",
        "3xl": "xxxl", "3x": "xxxl", "xxx": "xxxl",
        "4xl": "xxxxl", "4x": "xxxxl", "xxxx": "xxxxl",
        "5xl": "xxxxxl", "5x": "xxxxxl",
    }

    def __init__(self):
        self.extractor = InvoiceExtractionService()

    def aggregate_invoices(self, files: list) -> dict:
        """
        Process multiple invoice files and return aggregated data grouped by client.

        Args:
            files: List of uploaded file objects (PDF or images: PNG, JPG, JPEG, WebP, GIF, BMP)

        Returns:
            Comprehensive dict with clients, invoices_processed, unmatched_items,
            warnings, purchase_orders, and overall summary
        """
        client_data = {}  # {client_id: client_entry}
        invoices_processed = []
        unmatched_items = []
        warnings = []
        purchase_orders_data = {}  # {po_id: po_details} - Track all distinct POs

        # Track overall statistics
        total_products_matched = 0
        total_services_matched = 0

        for file in files:
            result = self._process_invoice(
                file, client_data, invoices_processed, unmatched_items, warnings, purchase_orders_data
            )
            total_products_matched += result.get("products_matched", 0)
            total_services_matched += result.get("services_matched", 0)

        # Split vendor service costs equally among all clients
        self._split_vendor_service_costs(client_data)

        # Convert to final JSON structure
        clients_list = self._finalize_client_data(client_data)
        purchase_orders_list = self._finalize_purchase_orders(purchase_orders_data)

        # Calculate overall summary
        overall_summary = self._calculate_overall_summary(
            clients_list, invoices_processed, total_products_matched, total_services_matched
        )

        return {
            "success": True,
            "clients": clients_list,
            "purchase_orders": purchase_orders_list,
            "invoices_processed": invoices_processed,
            "unmatched_items": unmatched_items,
            "warnings": warnings,
            "summary": overall_summary,
        }

    def _process_invoice(
        self,
        file,
        client_data: dict,
        invoices_processed: list,
        unmatched_items: list,
        warnings: list,
        purchase_orders_data: dict,
    ) -> dict:
        """Process a single invoice file (PDF or image) and add to aggregation."""
        result = {"products_matched": 0, "services_matched": 0}

        try:
            # Step 1: Extract invoice data using AI (GPT-4o-mini vision)
            extracted = self.extractor.extract_from_file_object(file, file.name)
            print(f"Extracted invoice data: {extracted.model_dump_json(indent=2)}")
            # Step 2: Find Purchase Order
            po = self._find_po(extracted)
            if not po:
                po_ref = extracted.metadata.po_number or extracted.metadata.order_number
                invoices_processed.append({
                    "filename": file.name,
                    "invoice_number": extracted.metadata.invoice_number,
                    "vendor_name": extracted.vendor.name,
                    "status": "po_not_found",
                    "error": f"Purchase Order not found for reference: {po_ref}",
                })
                # Add all line items as unmatched
                for line_item in extracted.line_items:
                    unmatched_items.append({
                        "invoice_number": extracted.metadata.invoice_number,
                        "description": line_item.description,
                        "quantity": line_item.quantity,
                        "unit_price": str(line_item.unit_price),
                        "line_total": str(line_item.line_total),
                        "reason": f"Purchase Order not found for reference: {po_ref}",
                    })
                return result

            # Step 3: Track PO information (just store PO ID for later retrieval)
            if po.id not in purchase_orders_data:
                purchase_orders_data[po.id] = po

            # Step 4: Check vendor match
            vendor_warning = self._check_vendor_match(extracted, po)
            if vendor_warning:
                warnings.append(vendor_warning)

            # Step 5: Match and back-track each line item
            for line_item in extracted.line_items:
                matched = self._match_and_aggregate(
                    line_item, po, extracted, client_data, unmatched_items, warnings
                )
                if matched == "product":
                    result["products_matched"] += 1
                elif matched == "service":
                    result["services_matched"] += 1

            # Step 6: Record successful processing
            invoices_processed.append({
                "filename": file.name,
                "invoice_number": extracted.metadata.invoice_number,
                "invoice_date": str(extracted.metadata.invoice_date) if extracted.metadata.invoice_date else None,
                "vendor_name": extracted.vendor.name,
                "purchase_order_id": po.id,
                "purchase_order_code": po.code,
                "totals": {
                    "subtotal": str(extracted.totals.subtotal),
                    "tax_amount": str(extracted.totals.tax_amount),
                    "shipping_cost": str(extracted.totals.shipping_cost),
                    "discount_amount": str(extracted.totals.discount_amount),
                    "total": str(extracted.totals.total),
                    "balance_due": str(extracted.totals.balance_due),
                },
                "status": "matched",
            })

        except Exception as e:
            invoices_processed.append({
                "filename": file.name,
                "status": "extraction_failed",
                "error": str(e),
            })

        return result

    def _find_po(self, extracted: ExtractedInvoiceData) -> Optional[PurchaseOrder]:
        """
        Find Purchase Order by po_number, order_number, or tracking_number.

        Tries fields in priority order:
        1. po_number (customer's PO reference)
        2. order_number (vendor's order number)
        3. tracking_number
        4. work_order_number
        """
        fields = ["po_number", "order_number", "tracking_number", "work_order_number"]

        for field in fields:
            value = getattr(extracted.metadata, field, None)
            if value:
                code = self._extract_numeric_code(value)
                if code:
                    po = (
                        PurchaseOrder.objects.select_related("vendor", "project")
                        .prefetch_related(
                            "items__product__parent",
                            "items__client",
                            "items__client_order_item__order__client",
                            "items__client_order_item__order__project",
                            "vendor_services__vendor_service",
                        )
                        .filter(code=code)
                        .first()
                    )
                    if po:
                        return po
        return None

    def _extract_numeric_code(self, value: str) -> Optional[int]:
        """Extract numeric code from formats like 'PO# 3897', 'PO: 3897', etc."""
        if not value:
            return None

        value = value.strip()

        patterns = [
            r"^\d+$",  # Plain number
            r"(?:PO|P\.O\.|Purchase\s*Order|Order|Tracking|Ref)\s*[#:\s]*(\d+)",
            r"#\s*(\d+)",
            r":\s*(\d+)",
        ]

        for pattern in patterns:
            match = re.search(pattern, value, re.IGNORECASE)
            if match:
                num_str = match.group(1) if match.lastindex else match.group(0)
                try:
                    return int(num_str)
                except (ValueError, TypeError):
                    continue

        return None

    def _check_vendor_match(self, extracted: ExtractedInvoiceData, po: PurchaseOrder) -> Optional[str]:
        """Check if invoice vendor matches PO vendor, return warning if mismatch."""
        if not po.vendor:
            return None

        invoice_vendor = extracted.vendor.name.lower().strip()
        po_vendor = po.vendor.name.lower().strip()
        match_score = SequenceMatcher(None, invoice_vendor, po_vendor).ratio()

        if match_score < self.MATCH_THRESHOLD_HIGH:
            return (
                f"Invoice #{extracted.metadata.invoice_number} is from '{extracted.vendor.name}' "
                f"but Purchase Order is from '{po.vendor.name}'"
            )
        return None

    def _match_and_aggregate(
        self,
        line_item: InvoiceLineItem,
        po: PurchaseOrder,
        extracted: ExtractedInvoiceData,
        client_data: dict,
        unmatched_items: list,
        warnings: list,
    ) -> Optional[str]:
        """
        Match invoice line item to PO item or vendor service, then back-track to client.

        HANDLES MULTIPLE CLIENTS:
        If the same product is ordered by multiple clients in the same PO,
        splits the invoice quantity across all matching clients.

        BACK-TRACKING PATH:
        1. Find ALL matching PurchaseOrderItems by SKU/name/color/variant
        2. Split invoice quantity across matched items
        3. For each match:
           - From PurchaseOrderItem.client_order_item → get ClientOrderItem
           - From ClientOrderItem.order → get SellOrder
           - From SellOrder.client OR PurchaseOrderItem.client → get Client
           - Add to client_data with split quantity

        Returns: "product", "service", or None
        """
        # Try to match product - find ALL matching PO items (may have multiple clients)
        matching_items = self._find_all_matching_po_items(line_item, po)

        if matching_items:
            # Split invoice quantity across all matching clients
            remaining_qty = line_item.quantity
            products_added = 0

            for po_item, match_score in matching_items:
                # BACK-TRACK: PO Item → Client Order Item → Sell Order → Client
                client_order_item = po_item.client_order_item  # FK to client.OrderItem
                sell_order = client_order_item.order if client_order_item else None  # FK to client.Order
                client = po_item.client  # FK to ClientUser

                # Fallback: If no direct client, get from sell order
                if not client and sell_order:
                    client = sell_order.client

                if not client:
                    continue  # Skip this item if no client found

                # Calculate quantity for this client
                # Fill based on their PO quantity, but limited by remaining invoice qty
                qty_for_client = min(remaining_qty, po_item.quantity) if remaining_qty > 0 else 0

                # Create a modified line_item for this client with their portion of quantity
                client_line_item = deepcopy(line_item)
                client_line_item.quantity = qty_for_client

                # Adjust line_total proportionally
                if line_item.quantity > 0:
                    client_line_item.line_total = (line_item.line_total / line_item.quantity) * qty_for_client
                else:
                    client_line_item.line_total = Decimal("0.00")

                # Add product to client aggregation with split quantity
                self._add_product_to_client(
                    client_data, client, sell_order, client_order_item, po_item,
                    client_line_item, extracted, po, match_score
                )

                # Update remaining quantity
                remaining_qty -= qty_for_client
                products_added += 1

                # Add warning for low confidence matches
                if match_score < self.MATCH_THRESHOLD_MEDIUM:
                    client_name = getattr(client, "name", str(client))
                    warnings.append(
                        f"'{line_item.description}' - Uncertain match ({match_score:.0%}) for {client_name}"
                    )

            return "product" if products_added > 0 else None

        # Try to match vendor service
        vendor_service_match = self._find_matching_vendor_service(line_item, po)
        if vendor_service_match:
            ovs, service_score = vendor_service_match

            # For services, add to ALL clients in this PO
            # Services like setup fees, screen printing should be allocated to all clients
            clients_in_po = set()

            # Collect all unique clients from PO items
            for po_item in po.items.select_related("client", "client_order_item__order__client").all():
                client_order_item = po_item.client_order_item
                sell_order = client_order_item.order if client_order_item else None
                client = po_item.client or (sell_order.client if sell_order else None)

                if client:
                    clients_in_po.add((client.id, client))

            # If no clients found in items, try PO level client
            if not clients_in_po and po.client:
                clients_in_po.add((po.client.id, po.client))

            # Add service to each client
            for client_id, client in clients_in_po:
                self._add_service_to_client(
                    client_data, client, ovs, line_item, extracted, po, service_score
                )

            return "service" if clients_in_po else None

        # No match found
        unmatched_items.append({
            "invoice_number": extracted.metadata.invoice_number,
            "description": line_item.description,
            "quantity": line_item.quantity,
            "unit_price": str(line_item.unit_price),
            "line_total": str(line_item.line_total),
            "reason": "No matching product or service found in Purchase Order",
        })
        return None

    def _find_all_matching_po_items(
        self, line_item: InvoiceLineItem, po: PurchaseOrder
    ) -> list[tuple[OrderItem, float]]:
        """
        Find ALL matching PO items for an invoice line item FOR THE BEST MATCHING PRODUCT.

        IMPORTANT: This handles the case where the same product is ordered by multiple clients,
        but does NOT return matches for different products. Only the BEST matching product's
        PO items are returned.

        Example:
        - Invoice line "73030005" matches:
          * Product A (SKU: 73030005) with score 1.0
          * Product B (SKU: 28330005) with score 0.75
        - Returns: Only PO items for Product A (highest score)

        Uses same algorithm as InvoiceMatchingService for consistency:
        1. Pre-filter by variant (size/color) using exact matching
        2. SKU exact match → score = 1.0
        3. SKU fuzzy match (SequenceMatcher)
        4. Product name similarity (SequenceMatcher)
        5. Token-based matching
        6. Parent product name (for variants)
        7. Color/Size exact matching score

        Returns: List of (po_item, match_score) tuples for ALL items of the BEST matching product,
                 sorted by match score (highest first)
        """
        matching_items = []

        po_items = po.items.select_related(
            "product__parent", "client", "client_order_item__order__client", "client_order_item__order__project"
        ).all()

        # Build search terms for token-based matching
        search_terms = self._build_search_terms(line_item)

        for po_item in po_items:
            product = po_item.product
            if not product:
                continue

            # Pre-filter: Check variant match (size/color) - prevents "L" matching "XL"
            if not self._variant_matches_invoice(product, line_item):
                continue

            score = self._calculate_match_score(search_terms, product, line_item)

            # Add to matches if score meets threshold
            if score >= self.MATCH_THRESHOLD:
                matching_items.append((po_item, score))

        if not matching_items:
            return []

        # Group by product_id to find the best matching product
        product_groups = defaultdict(list)
        for po_item, score in matching_items:
            product_groups[po_item.product.id].append((po_item, score))

        # Find the highest score across all products
        best_score = max(score for _, score in matching_items)

        # Return ONLY the PO items for product(s) with the best score
        best_product_items = []
        for product_id, items in product_groups.items():
            # Check if this product has the best score
            product_best_score = max(score for _, score in items)
            if product_best_score == best_score:
                # Add all PO items for this product (handles multi-client case)
                best_product_items.extend(items)

        # Sort by match score (highest first)
        best_product_items.sort(key=lambda x: x[1], reverse=True)

        return best_product_items

    def _find_matching_po_item(
        self, line_item: InvoiceLineItem, po: PurchaseOrder
    ) -> tuple[Optional[OrderItem], float]:
        """
        Find the BEST matching PO item using multi-strategy matching.

        DEPRECATED: Use _find_all_matching_po_items() for multi-client handling.
        This method is kept for backward compatibility.

        Uses same algorithm as InvoiceMatchingService for consistency:
        1. Pre-filter by variant (size/color) using exact matching
        2. SKU exact match → return immediately (score = 1.0)
        3. SKU fuzzy match (SequenceMatcher)
        4. Product name similarity (SequenceMatcher)
        5. Token-based matching
        6. Parent product name (for variants)
        7. Color/Size exact matching score

        Returns: (matched_po_item, match_score) or (None, 0)
        """
        matching_items = self._find_all_matching_po_items(line_item, po)
        if matching_items:
            return matching_items[0]  # Return best match (highest score)
        return None, 0.0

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
        Same algorithm as InvoiceMatchingService for consistency.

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

    def _find_matching_vendor_service(
        self, line_item: InvoiceLineItem, po: PurchaseOrder
    ) -> Optional[tuple[OrderVendorService, float]]:
        """
        Try to match invoice line item to a vendor service.

        Services are identified by:
        - No size/color variants
        - Keywords like: setup, fee, charge, printing, screen, embroidery, ink

        Returns: (OrderVendorService, match_score) or None
        """
        # Common service keywords that indicate this is a service charge
        SERVICE_KEYWORDS = {
            'setup', 'set up', 'fee', 'charge', 'printing', 'print', 'screen',
            'embroidery', 'digitizing', 'ink', 'puff', 'flash', 'underbase',
            'receiving', 'counting', 'contract'
        }

        best_match = None
        best_score = 0.0

        for ovs in po.vendor_services.select_related("vendor_service").all():
            vendor_service = ovs.vendor_service
            if not vendor_service:
                continue

            search_terms = line_item.description.lower()
            service_name = (vendor_service.name or "").lower()
            service_desc = (vendor_service.description or "").lower()

            # Check if invoice item description contains service keywords
            has_service_keywords = any(keyword in search_terms for keyword in SERVICE_KEYWORDS)

            # Calculate match scores
            name_score = SequenceMatcher(None, search_terms, service_name).ratio()
            desc_score = SequenceMatcher(None, search_terms, service_desc).ratio() if service_desc else 0

            # Token-based matching (more lenient for services)
            search_tokens = set(t.strip() for t in search_terms.split() if len(t.strip()) > 2)
            token_score = 0
            if search_tokens:
                token_matches = sum(1 for t in search_tokens if t in service_name or t in service_desc)
                token_score = token_matches / len(search_tokens)

            # Keyword boost: If invoice has service keywords and service name also has them
            keyword_boost = 0
            if has_service_keywords:
                service_has_keywords = any(keyword in service_name or keyword in service_desc for keyword in SERVICE_KEYWORDS)
                if service_has_keywords:
                    keyword_boost = 0.3  # Boost score for service keyword match

            score = max(name_score, desc_score, token_score) + keyword_boost

            # Use lower threshold for services (0.4 instead of 0.5)
            SERVICE_THRESHOLD = 0.4
            if score > best_score and score >= SERVICE_THRESHOLD:
                best_score = score
                best_match = ovs

        return (best_match, best_score) if best_match else None

    def _normalize_value(self, value: str) -> str:
        """Normalize a value for comparison (lowercase, trim whitespace)."""
        if not value:
            return ""
        return re.sub(r'\s+', ' ', value.strip().lower())

    def _normalize_size(self, size: str) -> str:
        """Normalize size aliases (e.g., '2XL' -> 'xxl')."""
        normalized = size.lower().strip()
        return self.SIZE_ALIASES.get(normalized, normalized)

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

        # Non-variant products always match (will be scored lower by other criteria)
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

    def _get_confidence(self, score: float) -> str:
        """Get confidence level from match score."""
        if score >= self.MATCH_THRESHOLD_HIGH:
            return "high"
        elif score >= self.MATCH_THRESHOLD_MEDIUM:
            return "medium"
        return "low"

    def _add_product_to_client(
        self,
        client_data: dict,
        client,
        sell_order,
        client_order_item,  # client.OrderItem - the specific sell order item
        po_item: OrderItem,
        line_item: InvoiceLineItem,
        extracted: ExtractedInvoiceData,
        po: PurchaseOrder,
        match_score: float,
    ):
        """Add product/invoice info to client's aggregation."""
        client_id = client.id

        # Initialize client entry if not exists
        if client_id not in client_data:
            client_data[client_id] = {
                # Client info (grouped)
                "client": {
                    "id": client_id,
                    "name": getattr(client, "name", None) or str(client),
                    "email": getattr(client, "email", None),
                },
                "sell_orders": {},  # {sell_order_id: {...}}
                "vendor_services": [],
                "summary": {
                    "total_products": 0,
                    "total_products_cost": Decimal("0.00"),
                    "total_services_cost": Decimal("0.00"),
                    "grand_total": Decimal("0.00"),
                },
            }

        client_entry = client_data[client_id]

        # Get or create sell order entry
        so_id = sell_order.id if sell_order else "no_sell_order"
        if so_id not in client_entry["sell_orders"]:
            # Get project info if available
            project = sell_order.project if sell_order and hasattr(sell_order, "project") else None

            client_entry["sell_orders"][so_id] = {
                # Sell Order info (client.Order) - grouped
                "sell_order": {
                    "id": sell_order.id if sell_order else None,
                    "code": getattr(sell_order, "code", None) if sell_order else None,
                    "status": getattr(sell_order, "status", None) if sell_order else None,
                    "project": {
                        "id": project.id,
                        "name": project.name,
                    } if project else None,
                },
                "products": {},  # {product_id: {...}}
            }

        so_entry = client_entry["sell_orders"][so_id]

        # Get or create product entry
        product = po_item.product
        prod_id = product.id

        if prod_id not in so_entry["products"]:
            # Determine variant info
            is_variant = product.parent is not None
            parent_product = product.parent if is_variant else None

            so_entry["products"][prod_id] = {
                # Product info (grouped)
                "product": {
                    "id": prod_id,
                    "name": product.name,
                    "sku": product.sku,
                    "is_variant": is_variant,
                    "color": po_item.color or (line_item.color if line_item.color else None),
                    "unit_cost": str(product.unit_cost) if product.unit_cost else None,
                    "unit_price": str(product.unit_price) if product.unit_price else None,
                    "parent": {
                        "id": parent_product.id,
                        "name": parent_product.name,
                    } if parent_product else None,
                },
                # Sell Order Item info (client.OrderItem) - what client ordered from us
                "sell_order_item": {
                    "id": client_order_item.id if client_order_item else None,
                    "quantity": client_order_item.quantity if client_order_item else None,
                    "unit_price": str(client_order_item.unit_price) if client_order_item and client_order_item.unit_price else None,
                    "unit_cost": str(client_order_item.unit_cost) if client_order_item and client_order_item.unit_cost else None,
                    "status": client_order_item.status if client_order_item else None,
                    "color": client_order_item.color if client_order_item else None,
                } if client_order_item else None,
                # Invoice entries for this product
                "invoices": [],
                # Aggregated totals
                "totals": {
                    "quantity_invoiced": 0,
                    "cost": Decimal("0.00"),
                },
            }
            client_entry["summary"]["total_products"] += 1

        prod_entry = so_entry["products"][prod_id]

        # Add invoice line item info
        line_total = Decimal(str(line_item.line_total))
        prod_entry["invoices"].append({
            "invoice_number": extracted.metadata.invoice_number,
            "invoice_date": str(extracted.metadata.invoice_date) if extracted.metadata.invoice_date else None,
            # Invoice line item details (what invoice says)
            "line_item": {
                "description": line_item.description,
                "item_number": line_item.item_number,
                "quantity": line_item.quantity,
                "unit_price": str(line_item.unit_price),
                "line_total": str(line_item.line_total),
                "color": line_item.color,
                "size": line_item.size,
            },
            # Vendor info from invoice
            "vendor": {
                "id": po.vendor.id if po.vendor else None,
                "name": extracted.vendor.name,
                "vendor_type": po.vendor.vendor_type if po.vendor and po.vendor.vendor_type else "",
            },
            # Match info
            "match": {
                "confidence": self._get_confidence(match_score),
                "score": round(match_score, 2),
            },
            # Purchase Order info - where this invoice line item came from
            "purchase_order": {
                "id": po.id,
                "code": po.code,
                "vendor": {
                    "id": po.vendor.id if po.vendor else None,
                    "name": po.vendor.name if po.vendor else None,
                    "vendor_type": po.vendor.vendor_type if po.vendor and po.vendor.vendor_type else "",
                } if po.vendor else None,
                # Purchase Order Item - specific PO line item matched
                "purchase_order_item": {
                    "id": po_item.id,
                    "quantity": po_item.quantity,
                    "received_quantity": po_item.received_quantity,
                    "remaining_quantity": po_item.quantity - po_item.received_quantity,
                    "unit_cost": str(po_item.unit_cost) if hasattr(po_item, "unit_cost") and po_item.unit_cost else None,
                    "color": po_item.color,
                },
            },
        })

        # Update totals
        prod_entry["totals"]["quantity_invoiced"] += line_item.quantity
        prod_entry["totals"]["cost"] += line_total
        client_entry["summary"]["total_products_cost"] += line_total
        client_entry["summary"]["grand_total"] += line_total

    def _add_service_to_client(
        self,
        client_data: dict,
        client,
        ovs: OrderVendorService,
        line_item: InvoiceLineItem,
        extracted: ExtractedInvoiceData,
        po: PurchaseOrder,
        match_score: float,
    ):
        """Add vendor service/invoice info to client's aggregation."""
        client_id = client.id

        # Initialize client entry if not exists
        if client_id not in client_data:
            client_data[client_id] = {
                # Client info (grouped)
                "client": {
                    "id": client_id,
                    "name": getattr(client, "name", None) or str(client),
                    "email": getattr(client, "email", None),
                },
                "sell_orders": {},
                "vendor_services": [],
                "summary": {
                    "total_products": 0,
                    "total_products_cost": Decimal("0.00"),
                    "total_services_cost": Decimal("0.00"),
                    "grand_total": Decimal("0.00"),
                },
            }

        client_entry = client_data[client_id]
        vendor_service = ovs.vendor_service

        # Find or create service entry
        service_name = vendor_service.name if vendor_service else line_item.description
        service_entry = None

        for existing in client_entry["vendor_services"]:
            if existing["service"]["name"] == service_name:
                service_entry = existing
                break

        if not service_entry:
            service_entry = {
                # Service info (grouped)
                "service": {
                    "id": vendor_service.id if vendor_service else None,
                    "name": service_name,
                    "description": vendor_service.description if vendor_service else "",
                },
                "invoices": [],
                "totals": {
                    "quantity": 0,
                    "cost": Decimal("0.00"),
                },
            }
            client_entry["vendor_services"].append(service_entry)

        # Add invoice info
        line_total = Decimal(str(line_item.line_total))
        service_entry["invoices"].append({
            "invoice_number": extracted.metadata.invoice_number,
            "invoice_date": str(extracted.metadata.invoice_date) if extracted.metadata.invoice_date else None,
            # Invoice line item details
            "line_item": {
                "description": line_item.description,
                "quantity": line_item.quantity,
                "unit_price": str(line_item.unit_price),
                "line_total": str(line_item.line_total),
            },
            # Vendor info from invoice
            "vendor": {
                "id": po.vendor.id if po.vendor else None,
                "name": extracted.vendor.name,
                "vendor_type": po.vendor.vendor_type if po.vendor and po.vendor.vendor_type else "",
            },
            # Match info
            "match": {
                "confidence": self._get_confidence(match_score),
                "score": round(match_score, 2),
            },
            # Purchase Order info - where this service invoice came from
            "purchase_order": {
                "id": po.id,
                "code": po.code,
                "vendor": {
                    "id": po.vendor.id if po.vendor else None,
                    "name": po.vendor.name if po.vendor else None,
                    "vendor_type": po.vendor.vendor_type if po.vendor and po.vendor.vendor_type else "",
                } if po.vendor else None,
            },
        })

        # Update totals
        service_entry["totals"]["quantity"] += line_item.quantity
        service_entry["totals"]["cost"] += line_total
        client_entry["summary"]["total_services_cost"] += line_total
        client_entry["summary"]["grand_total"] += line_total

    def _split_vendor_service_costs(self, client_data: dict) -> None:
        """
        Split vendor service costs equally among all clients.

        When invoices have vendor services (like screen printing, setup fees),
        the cost is divided equally among ALL clients in the aggregation result.

        Example:
        - Invoice has "screen printing" service for $100
        - 2 clients in the result
        - Each client gets $50 for the service

        This modifies client_data in place.
        """
        total_clients = len(client_data)
        if total_clients <= 1:
            return  # No splitting needed for 0 or 1 client

        # Split each client's vendor service costs
        for client_entry in client_data.values():
            for service in client_entry.get("vendor_services", []):
                # Divide service cost by total clients
                original_cost = service["totals"]["cost"]
                split_cost = original_cost / Decimal(str(total_clients))

                # Update service totals
                service["totals"]["cost"] = split_cost

                # Update each invoice's line_total in the service
                for invoice in service.get("invoices", []):
                    line_item = invoice.get("line_item", {})
                    if line_item.get("line_total"):
                        original_line_total = Decimal(str(line_item["line_total"]))
                        line_item["line_total"] = str(original_line_total / Decimal(str(total_clients)))

            # Recalculate client summary totals
            total_services_cost = Decimal("0.00")
            for service in client_entry.get("vendor_services", []):
                total_services_cost += service["totals"]["cost"]

            # Update summary
            client_entry["summary"]["total_services_cost"] = total_services_cost
            client_entry["summary"]["grand_total"] = (
                client_entry["summary"]["total_products_cost"] + total_services_cost
            )

    def _finalize_purchase_orders(self, purchase_orders_data: dict) -> list:
        """
        Convert purchase_orders_data to simple list with basic info.

        Returns list of POs with:
        - id: PO ID
        - code: PO code
        - vendor_name: Vendor name
        """
        po_list = []

        for po in purchase_orders_data.values():
            po_list.append({
                "id": po.id,
                "code": po.code,
                "vendor_name": po.vendor.name if po.vendor else None,
            })

        return po_list

    def _finalize_client_data(self, client_data: dict) -> list:
        """Convert client_data dicts to final JSON-serializable list."""
        clients_list = []

        for client_entry in client_data.values():
            # Convert sell_orders dict to list
            sell_orders_list = []
            for so_entry in client_entry["sell_orders"].values():
                # Convert products dict to list
                products_list = []
                for prod_entry in so_entry["products"].values():
                    # Convert Decimal to string in totals
                    prod_entry["totals"]["cost"] = str(prod_entry["totals"]["cost"])
                    products_list.append(prod_entry)
                so_entry["products"] = products_list
                sell_orders_list.append(so_entry)

            client_entry["sell_orders"] = sell_orders_list

            # Convert vendor_services totals to string
            for service in client_entry["vendor_services"]:
                service["totals"]["cost"] = str(service["totals"]["cost"])

            # Convert summary totals to string
            client_entry["summary"]["total_products_cost"] = str(client_entry["summary"]["total_products_cost"])
            client_entry["summary"]["total_services_cost"] = str(client_entry["summary"]["total_services_cost"])
            client_entry["summary"]["grand_total"] = str(client_entry["summary"]["grand_total"])

            clients_list.append(client_entry)

        return clients_list

    def _calculate_overall_summary(
        self,
        clients_list: list,
        invoices_processed: list,
        total_products_matched: int,
        total_services_matched: int,
    ) -> dict:
        """Calculate overall summary statistics."""
        total_invoices = len(invoices_processed)
        successful_matches = sum(1 for inv in invoices_processed if inv.get("status") == "matched")

        total_cost = Decimal("0.00")
        for client in clients_list:
            total_cost += Decimal(client["summary"]["grand_total"])

        return {
            "total_invoices": total_invoices,
            "successful_matches": successful_matches,
            "failed_matches": total_invoices - successful_matches,
            "total_clients": len(clients_list),
            "total_products_matched": total_products_matched,
            "total_services_matched": total_services_matched,
            "total_cost": str(total_cost),
        }
