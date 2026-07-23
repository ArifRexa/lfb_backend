"""
Toast Daily Sales Summary email parser.

Processes Toast/Ctuit sales summary emails with XLSX or CSV attachments
containing merchandise sales data by store.

Follows the C4 specification with:
- Metadata extraction (store name, date) from email
- Exact and fuzzy matching for SKU mapping
- Idempotency hash to prevent duplicate processing
- HTML and plain text email support
"""

import csv
import hashlib
import io
import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from integration.models import (
    DemandSignal,
    GmailEmail,
    ProcessingStatus,
    ToastItemMapping,
    ToastSalesEmail,
)

logger = logging.getLogger(__name__)

PROCESSING_LEASE = timedelta(minutes=30)


TOAST_SENDER_PATTERNS = [
    r"noreply@compeat\.com",
    r"reportingmerchweekly.*@hattieb\.com",
]

TOAST_SUBJECT_PATTERNS = [
    r"Hattie B's[^.]*Merch.*Sales.*Prior.*Week",
    r"Merch.*Sales.*Prior.*Week",
    r"Ctuit.*Export.*Merch.*Sales",
]


class ToastEmailParser:
    """
    Parser for Toast Daily Sales Summary emails.

    Detects emails from noreply@compeat.com with subject containing
    "Hattie B's Merch Sales Prior Week By Store" and parses spreadsheet attachments.
    """

    def __init__(self):
        self.sender_patterns = TOAST_SENDER_PATTERNS
        self.subject_patterns = TOAST_SUBJECT_PATTERNS

    def can_parse(self, email: GmailEmail) -> bool:
        """Check if this email is a Toast sales summary email."""
        sender_email = (email.sender_email or "").lower()
        subject = email.subject or ""

        sender_match = any(
            re.search(pattern, sender_email, re.IGNORECASE)
            for pattern in self.sender_patterns
        )

        subject_match = any(
            re.search(pattern, subject, re.IGNORECASE)
            for pattern in self.subject_patterns
        )

        return sender_match and subject_match

    def parse(self, gmail_email: GmailEmail) -> Dict[str, Any]:
        """
        Parse a Toast sales email and create DemandSignal records.

        Args:
            gmail_email: GmailEmail instance

        Returns:
            Processing result dict
        """
        toast_record, skip_reason = self._claim_processing(gmail_email)
        if skip_reason:
            return {
                "status": "skipped",
                "reason": skip_reason,
                "toast_record_id": toast_record.id,
            }

        try:
            metadata = self._extract_metadata(gmail_email)

            # XLSX/CSV report attachments use the same canonical persistence
            # path as the authenticated upload API. That path splits the report
            # by store, applies MOQ, creates client suggestions, and reserves
            # matched inventory exactly once for this Gmail record.
            report_result = self._process_canonical_sales_report(
                gmail_email,
                toast_record,
                metadata,
            )
            if report_result is not None:
                return report_result

            csv_data = self._extract_csv_from_email(gmail_email)
            if not csv_data:
                toast_record.mark_failed("No CSV data found in email or attachments")
                return {"status": "failed", "error": "No CSV data found"}

            line_items = self._parse_csv(csv_data)
            if not line_items:
                toast_record.mark_failed("No valid line items found in CSV")
                return {"status": "failed", "error": "No valid line items"}

            mapped_items, unmapped_items = self._map_items_to_products(
                line_items, metadata.get("store_name")
            )

            total_revenue = sum(item.get("revenue", 0) for item in mapped_items)

            total_items = len(line_items)
            unmapped_count = len(unmapped_items)
            confidence = 1 - (unmapped_count / total_items) if total_items > 0 else 0.0

            idempotency_hash = self._generate_idempotency_hash(
                metadata.get("store_name"),
                str(metadata.get("sales_date")) if metadata.get("sales_date") else None,
                line_items,
            )

            existing = DemandSignal.objects.filter(
                idempotency_hash=idempotency_hash
            ).exists()
            if existing:
                toast_record.mark_completed(
                    {
                        "status": "skipped",
                        "reason": "duplicate_email",
                    }
                )
                return {"status": "skipped", "reason": "duplicate_email"}

            toast_record.idempotency_hash = idempotency_hash
            toast_record.raw_payload = {
                "parser": "toast_daily_sales_summary",
                "version": "2.0",
                "sender_email": gmail_email.sender_email,
                "subject": gmail_email.subject,
                "metadata": metadata,
                "line_items_raw": line_items,
            }
            toast_record.sales_date = metadata.get("sales_date")
            if metadata.get("location"):
                toast_record.store = metadata["location"]

            with transaction.atomic():
                demands_created = self._create_demand_signals(
                    mapped_items,
                    toast_record,
                    gmail_email,
                    confidence,
                    idempotency_hash,
                )

                toast_record.total_items = total_items
                toast_record.mapped_items = len(mapped_items)
                toast_record.unmapped_items = unmapped_items
                toast_record.confidence = confidence
                toast_record.demands_created = demands_created
                toast_record.requires_review = confidence < 0.85 or unmapped_count > 0

                toast_record.processing_result = {
                    "total_items": total_items,
                    "mapped_items": len(mapped_items),
                    "unmapped_count": unmapped_count,
                    "total_revenue": total_revenue,
                    "metadata": metadata,
                }

                if toast_record.requires_review:
                    toast_record.processing_status = ProcessingStatus.PENDING
                    self._create_unmapped_item_actions(
                        unmapped_items, toast_record, gmail_email
                    )
                else:
                    toast_record.mark_completed(toast_record.processing_result)

            logger.info(
                f"Toast email {gmail_email.id} processed: "
                f"{demands_created} demand signals, confidence={confidence:.2f}"
            )

            return {
                "status": "success",
                "toast_record_id": toast_record.id,
                "total_items": total_items,
                "mapped_items": len(mapped_items),
                "unmapped_items": unmapped_count,
                "demands_created": demands_created,
                "confidence": confidence,
                "requires_review": toast_record.requires_review,
            }

        except Exception as e:
            logger.error(
                f"Error processing Toast email {gmail_email.id}: {e}", exc_info=True
            )
            toast_record.mark_failed(str(e))
            return {"status": "failed", "error": str(e)}

    def _claim_processing(
        self, gmail_email: GmailEmail
    ) -> tuple[ToastSalesEmail, Optional[str]]:
        """Atomically claim one Gmail record for processing.

        Failed records and abandoned processing leases can be retried. Pending
        records awaiting manual review remain untouched.
        """
        now = timezone.now()
        toast_record, created = ToastSalesEmail.objects.get_or_create(
            gmail_email=gmail_email,
            defaults={
                "processing_status": ToastSalesEmail.ProcessingStatus.PROCESSING,
                "idempotency_hash": f"gmail-email:{gmail_email.id}",
            },
        )
        if created:
            return toast_record, None

        stale_before = now - PROCESSING_LEASE
        claimed = (
            ToastSalesEmail.objects.filter(pk=toast_record.pk)
            .filter(
                Q(processing_status=ToastSalesEmail.ProcessingStatus.FAILED)
                | Q(
                    processing_status=ToastSalesEmail.ProcessingStatus.PENDING,
                    requires_review=False,
                )
                | Q(
                    processing_status=ToastSalesEmail.ProcessingStatus.PROCESSING,
                    updated_at__lt=stale_before,
                )
            )
            .update(
                processing_status=ToastSalesEmail.ProcessingStatus.PROCESSING,
                updated_at=now,
            )
        )
        toast_record.refresh_from_db()
        if claimed:
            return toast_record, None

        if toast_record.processing_status == ToastSalesEmail.ProcessingStatus.COMPLETED:
            return toast_record, "already_processed"
        if (
            toast_record.processing_status
            == ToastSalesEmail.ProcessingStatus.PROCESSING
        ):
            return toast_record, "already_processing"
        if (
            toast_record.processing_status == ToastSalesEmail.ProcessingStatus.PENDING
            and toast_record.requires_review
        ):
            return toast_record, "awaiting_review"
        return toast_record, f"not_retryable:{toast_record.processing_status}"

    def _process_canonical_sales_report(
        self,
        gmail_email: GmailEmail,
        toast_record: ToastSalesEmail,
        metadata: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Persist a structured report and its completion marker atomically."""
        claimed_at = toast_record.updated_at
        with transaction.atomic():
            toast_record = ToastSalesEmail.objects.select_for_update().get(
                pk=toast_record.pk
            )
            if (
                toast_record.processing_status
                != ToastSalesEmail.ProcessingStatus.PROCESSING
                or toast_record.updated_at != claimed_at
            ):
                return {
                    "status": "skipped",
                    "reason": "processing_claim_lost",
                    "toast_record_id": toast_record.id,
                }

            report_result = self._process_sales_report_attachment(gmail_email)
            if report_result is None:
                return None

            extracted = report_result["extracted"]
            database_result = report_result["database"]
            stores = next(iter(extracted["data"][0].values()), {})
            total_items = sum(len(items) for items in stores.values())
            suggestion_ids = [
                row["restock_suggestion_id"]
                for row in database_result.get("updated_stores", [])
            ]
            processing_result = {
                "source": "sales_report_attachment",
                "week_key": database_result.get("week_key"),
                "date_sheet": database_result.get("date_sheet"),
                "restock_suggestion_ids": suggestion_ids,
                "unmapped_stores": database_result.get("unmapped_stores", []),
            }
            toast_record.raw_payload = {
                "parser": "canonical_sales_report",
                "version": "3.0",
                "sender_email": gmail_email.sender_email,
                "subject": gmail_email.subject,
                "attachment": report_result["filename"],
            }
            toast_record.sales_date = metadata.get("sales_date")
            if metadata.get("location"):
                toast_record.store = metadata["location"]
            toast_record.total_items = total_items
            toast_record.mapped_items = total_items
            toast_record.unmapped_items = []
            toast_record.confidence = 1.0
            toast_record.demands_created = 0
            toast_record.requires_review = False
            toast_record.processing_result = processing_result
            toast_record.processing_status = ToastSalesEmail.ProcessingStatus.COMPLETED
            toast_record.save(
                update_fields=[
                    "raw_payload",
                    "sales_date",
                    "store",
                    "total_items",
                    "mapped_items",
                    "unmapped_items",
                    "confidence",
                    "demands_created",
                    "requires_review",
                    "processing_result",
                    "processing_status",
                    "updated_at",
                ]
            )
            return {
                "status": "success",
                "toast_record_id": toast_record.id,
                "total_items": total_items,
                "mapped_items": total_items,
                "unmapped_items": 0,
                "demands_created": 0,
                "restock_suggestions_created": len(suggestion_ids),
                "restock_suggestion_ids": suggestion_ids,
                "requires_review": False,
            }

    def _extract_metadata(self, gmail_email: GmailEmail) -> Dict[str, Any]:
        """
        Extract store name and date from email subject and body.

        Per C4 spec:
        - Store name from subject (e.g., "Hattie B's [Store Name]...")
        - Date from body (e.g., "run on 05/15/25")
        """
        metadata = {
            "store_name": None,
            "sales_date": None,
            "location": None,
        }

        subject = gmail_email.subject or ""

        store_match = re.search(r"Hattie B's\s*([^.]+)", subject)
        if store_match:
            store_name = store_match.group(1).strip()
            if "Merch" in store_name:
                store_name = store_name.split("Merch")[0].strip()
            metadata["store_name"] = store_name

            from inventory.models import Location

            location = Location.objects.filter(name__iexact=store_name).first()
            if location:
                metadata["location"] = location

        body = (gmail_email.body_text or "")[:1000]
        date_match = re.search(r"run on (\d{1,2}/\d{1,2}/\d{2,4})", body)
        if date_match:
            try:
                parsed_date = datetime.strptime(date_match.group(1), "%m/%d/%y")
                metadata["sales_date"] = parsed_date.date()
            except ValueError:
                try:
                    parsed_date = datetime.strptime(date_match.group(1), "%m/%d/%Y")
                    metadata["sales_date"] = parsed_date.date()
                except ValueError:
                    pass

        return metadata

    def _extract_csv_from_email(self, gmail_email: GmailEmail) -> Optional[str]:
        """
        Extract CSV data from email body or attachments.

        Handles both plain text and HTML emails.
        """
        body = gmail_email.body_text or ""

        csv_markers = ["MasterSaleDepartment", "ItemName", "SaleDepartment"]
        for marker in csv_markers:
            if marker in body:
                start_idx = body.find(marker)
                return body[start_idx:]

        if gmail_email.body_html:
            from bs4 import BeautifulSoup

            try:
                soup = BeautifulSoup(gmail_email.body_html, "html.parser")
                text = soup.get_text()
                for marker in csv_markers:
                    if marker in text:
                        start_idx = text.find(marker)
                        return text[start_idx:]
            except Exception:
                pass

        attachments = gmail_email.attachments_metadata or []
        for att in attachments:
            filename = att.get("filename", "").lower()
            if filename.endswith(".csv") or "merch" in filename or "sales" in filename:
                asset_id = att.get("asset_id")
                if asset_id:
                    csv_content = self._get_csv_from_asset(asset_id)
                    if csv_content:
                        return csv_content

        return None

    def _process_sales_report_attachment(
        self, gmail_email: GmailEmail
    ) -> Optional[Dict[str, Any]]:
        """Route a structured emailed spreadsheet through the upload service."""
        from client.services.sales_report_extractor import (
            SalesReportFormatError,
            extract_sales_report,
            persist_sales_report,
        )
        from library.models import Asset

        for attachment in gmail_email.attachments_metadata or []:
            filename = str(attachment.get("filename") or "")
            if not filename.lower().endswith((".xlsx", ".csv")):
                continue
            asset_id = attachment.get("asset_id")
            if not asset_id:
                continue
            try:
                asset = Asset.objects.get(pk=asset_id)
                asset.file.open("rb")
                try:
                    extracted = extract_sales_report(asset.file)
                finally:
                    asset.file.close()
            except (Asset.DoesNotExist, SalesReportFormatError):
                continue

            return {
                "filename": filename,
                "extracted": extracted,
                "database": persist_sales_report(extracted),
            }
        return None

    def _get_csv_from_asset(self, asset_id: str) -> Optional[str]:
        """Get CSV content from an asset."""
        from library.models import Asset

        try:
            asset = Asset.objects.get(id=asset_id)
            if asset.file:
                content = asset.file.read()
                if isinstance(content, bytes):
                    content = content.decode("utf-8", errors="ignore")
                return content
        except Exception as e:
            logger.warning(f"Failed to read asset {asset_id}: {e}")
        return None

    def _parse_csv(self, csv_content: str) -> List[Dict[str, Any]]:
        """Parse CSV content into line items."""
        line_items = []
        try:
            lines = csv_content.strip().split("\n")
            if len(lines) < 2:
                return []

            delimiter = "\t" if "\t" in lines[0] else ","
            reader = csv.reader(io.StringIO(csv_content), delimiter=delimiter)
            headers = next(reader)

            column_map = self._map_csv_columns(headers)

            for row in reader:
                if len(row) < 4:
                    continue

                item = self._parse_csv_row(row, column_map)
                if item and item.get("quantity_sold", 0) > 0:
                    line_items.append(item)

        except Exception as e:
            logger.error(f"Error parsing CSV: {e}", exc_info=True)

        return line_items

    def _map_csv_columns(self, headers: list) -> dict:
        """Map CSV headers to column indices."""
        column_map = {
            "item_name": -1,
            "item_number": -1,
            "department": -1,
            "store_columns": [],
        }

        for i, header in enumerate(headers):
            header_lower = header.lower().strip()
            if "itemname" in header_lower:
                column_map["item_name"] = i
            elif "itemnumber" in header_lower:
                column_map["item_number"] = i
            elif "saledepartment" in header_lower:
                column_map["department"] = i

            if "_qty" in header_lower:
                base_num = re.sub(r"_\w+$", "", header)
                column_map["store_columns"].append((base_num, i))

        return column_map

    def _parse_csv_row(self, row: list, column_map: dict) -> Optional[dict]:
        """Parse a single CSV row into a line item dict."""
        item_name_idx = column_map["item_name"]
        if item_name_idx < 0 or item_name_idx >= len(row):
            return None

        item_name = row[item_name_idx].strip()
        if not item_name or item_name == "ItemName":
            return None

        item_number = ""
        if column_map["item_number"] >= 0 and column_map["item_number"] < len(row):
            item_number = row[column_map["item_number"]].strip()

        department = ""
        if column_map["department"] >= 0 and column_map["department"] < len(row):
            department = row[column_map["department"]].strip()

        total_quantity = 0
        total_revenue = 0.0

        for base_num, qty_idx in column_map.get("store_columns", []):
            if qty_idx < len(row):
                try:
                    qty = int(float(row[qty_idx])) if row[qty_idx].strip() else 0
                    total_quantity += qty
                except (ValueError, IndexError):
                    pass

            gross_idx = qty_idx - 1
            if gross_idx >= 0 and gross_idx < len(row):
                try:
                    revenue = (
                        float(row[gross_idx].strip()) if row[gross_idx].strip() else 0.0
                    )
                    total_revenue += revenue
                except (ValueError, IndexError):
                    pass

        return {
            "item_name": item_name,
            "item_number": item_number,
            "department": department,
            "quantity_sold": total_quantity,
            "revenue": total_revenue,
        }

    def _map_items_to_products(
        self, line_items: List[dict], store_name: Optional[str]
    ) -> Tuple[List[dict], List[dict]]:
        """
        Map line items to Products using ToastItemMapping.

        Per C4 spec:
        - Step 1: Exact match (store-specific then global)
        - Step 2: Fuzzy match if no exact match
        """
        mapped_items = []
        unmapped_items = []

        for item in line_items:
            product, mapping_type, confidence = self._map_to_product(
                item["item_name"], store_name
            )

            if product:
                mapped_items.append(
                    {
                        "product": product,
                        "item_name": item["item_name"],
                        "quantity_sold": item["quantity_sold"],
                        "revenue": item["revenue"],
                        "mapping_type": mapping_type,
                        "confidence": confidence,
                    }
                )
            else:
                unmapped_items.append(
                    {
                        "item_name": item["item_name"],
                        "item_number": item.get("item_number"),
                        "department": item.get("department"),
                        "quantity_sold": item["quantity_sold"],
                        "revenue": item["revenue"],
                        "suggested_action": "map_toast_item",
                    }
                )

        return mapped_items, unmapped_items

    def _map_to_product(
        self, item_name: str, store_name: Optional[str]
    ) -> Tuple[Optional[Any], str, float]:
        """
        Map a Toast item name to a Product.

        Returns:
            Tuple of (product, mapping_type, confidence)
        """

        mapping = self._find_exact_mapping(item_name, store_name)
        if mapping:
            return mapping.product, mapping.mapping_type, mapping.confidence_score

        fuzzy_result = self._fuzzy_match_product(item_name)
        if fuzzy_result:
            return (
                fuzzy_result["product"],
                ToastItemMapping.MappingType.FUZZY,
                fuzzy_result["confidence"],
            )

        return None, "", 0.0

    def _find_exact_mapping(self, item_name: str, store_name: Optional[str]):
        """
        Find exact mapping for item name.

        Step 1: Store-specific mapping
        Step 2: Global mapping (store is NULL)
        """
        from inventory.models import Location

        location = None
        if store_name:
            location = Location.objects.filter(name__iexact=store_name).first()

        if location:
            mapping = ToastItemMapping.objects.filter(
                toast_item_name__iexact=item_name,
                store=location,
                is_active=True,
            ).first()
            if mapping:
                return mapping

        mapping = ToastItemMapping.objects.filter(
            toast_item_name__iexact=item_name,
            store__isnull=True,
            is_active=True,
        ).first()
        if mapping:
            return mapping

        return None

    def _fuzzy_match_product(self, item_name: str) -> Optional[Dict[str, Any]]:
        """
        Fuzzy match item name to a Product using thefuzz.

        Per C4 spec: Score > 90 to match.
        """
        try:
            from thefuzz import fuzz
        except ImportError:
            logger.warning("thefuzz not installed, skipping fuzzy matching")
            return None

        global_mappings = ToastItemMapping.objects.filter(
            store__isnull=True,
            is_active=True,
        ).select_related("product")

        if not global_mappings.exists():
            return None

        choices = {
            mapping.toast_item_name: mapping.product for mapping in global_mappings
        }

        if not choices:
            return None

        item_name_normalized = item_name.lower().strip()

        best_match = None
        best_score = 0

        for toast_name, product in choices.items():
            score = fuzz.ratio(item_name_normalized, toast_name.lower())
            partial_score = fuzz.partial_ratio(item_name_normalized, toast_name.lower())

            max_score = max(score, partial_score)

            if max_score > best_score:
                best_score = max_score
                best_match = product

        if best_score > 90 and best_match:
            return {
                "product": best_match,
                "confidence": best_score / 100.0,
                "matched_name": item_name,
            }

        return None

    def _generate_idempotency_hash(
        self,
        store_name: Optional[str],
        sales_date: Optional[str],
        line_items: List[dict],
    ) -> str:
        """Generate idempotency hash per C4 spec: (store, date_range, line_items)."""
        hash_data = f"{store_name or ''}|{sales_date or ''}"
        sorted_items = sorted(line_items, key=lambda x: x["item_name"])
        for item in sorted_items:
            hash_data += (
                f"|{item['item_name']}:{item['quantity_sold']}:{item['revenue']}"
            )
        return hashlib.sha256(hash_data.encode()).hexdigest()[:32]

    def _create_demand_signals(
        self,
        mapped_items: List[dict],
        toast_record: ToastSalesEmail,
        gmail_email: GmailEmail,
        confidence: float,
        base_idempotency_hash: str,
    ) -> int:
        """Create DemandSignal records from mapped items."""
        client = None
        if gmail_email.client and hasattr(gmail_email.client, "clientprofile"):
            client = gmail_email.client

        location = toast_record.store

        demands_created = 0
        for i, item in enumerate(mapped_items):
            idempotency_hash = f"{base_idempotency_hash}:{item['product'].id}:{i}"

            try:
                DemandSignal.objects.create(
                    product=item["product"],
                    location=location,
                    client=client,
                    quantity_sold=item["quantity_sold"],
                    revenue=Decimal(str(item["revenue"]))
                    if item.get("revenue")
                    else None,
                    sales_date=toast_record.sales_date or timezone.now().date(),
                    source=DemandSignal.SourceType.TOAST,
                    source_email=toast_record,
                    raw_payload=item,
                    idempotency_hash=idempotency_hash,
                    confidence=confidence,
                )
                demands_created += 1
            except Exception as e:
                logger.error(
                    f"Failed to create DemandSignal for product {item['product'].id}: {e}"
                )

        return demands_created

    def _create_unmapped_item_actions(
        self,
        unmapped_items: List[dict],
        toast_record: ToastSalesEmail,
        gmail_email: GmailEmail,
    ):
        """
        Log unmapped items for review by Bravo agent.

        Per C4 spec: Unmapped items are stored in ToastSalesEmail.unmapped_items
        and can be queried by the Bravo agent when implemented.
        """
        logger.warning(
            f"Toast email {gmail_email.id} has {len(unmapped_items)} unmapped items. "
            f"Store: {toast_record.store.name if toast_record.store else 'Unknown'}, "
            f"Items: {[item['item_name'] for item in unmapped_items]}"
        )


def process_toast_email(email_id: int) -> Dict[str, Any]:
    """
    Process a Gmail email as a Toast sales summary.

    Entry point for Celery task.
    """
    try:
        gmail_email = GmailEmail.objects.get(id=email_id)
    except GmailEmail.DoesNotExist:
        return {"status": "error", "error": f"GmailEmail {email_id} not found"}

    parser = ToastEmailParser()

    if not parser.can_parse(gmail_email):
        return {"status": "skipped", "reason": "not_toast_email"}

    return parser.parse(gmail_email)
