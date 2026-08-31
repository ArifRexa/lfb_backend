"""
/home/af/projects/arif/jatratech/lfb_backend/purchase_order/services/po_tracking.py
Service for PO tracking from vendor emails.
Detects vendor emails, extracts PO identifiers and status updates,
and automatically updates Purchase Order statuses.
"""

import logging
from typing import Optional

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from ai_agents.observability.openai_client import get_openai_client
from ai_agents.observability.traceable import trace_llm_operation

from purchase_order.constants import OrderStatusChoices
from purchase_order.models import Order
from purchase_order.models.vendor import Vendor
from purchase_order.schemas.po_tracking import VendorEmailStatusUpdate
from purchase_order.services.invoice_matching import (
    extract_po_code_from_text,
    extract_tracking_number_from_text,
)

logger = logging.getLogger(__name__)


PO_EXTRACTION_SYSTEM_PROMPT = """\
You are a Purchase Order tracking assistant. Extract PO status update information from vendor emails.

Your task: Read the email and determine if it communicates a PO status change (shipped, delivered, accepted, etc.).

STATUS VALUES (extract exactly one of these if detected):
- pending: Order is pending, not yet placed
- sent: Order has been sent to vendor
- placed: Order has been placed with vendor
- accepted: Vendor has accepted the order
- in_transit: Order is in transit / shipped
- out_for_delivery: Order is out for delivery
- delivered: Order has been delivered
- processed: Order has been processed
- returned: Order has been returned

CRITICAL RULES:
1. po_code: Extract the NUMERIC PO code from the email. Look for patterns like "PO#12345", "PO: 12345", "Order #12345", "PO-12345", or standalone numbers near "order" or "PO" references. Return ONLY the integer.
2. detected_status: Map the email's language to the exact status value above. Examples:
   - "your order has shipped" → "in_transit"
   - "order delivered" → "delivered"
   - "we have accepted your order" → "accepted"
   - "out for delivery" → "out_for_delivery"
   - "order processed" → "processed"
3. tracking_number: Extract the shipping tracking number if mentioned.
   Look for these common carrier patterns:
   - UPS: starts with "1Z" followed by 16 characters (e.g., "1Z999AA10123456784")
   - FedEx: 12 to 22 digits (e.g., "74899999999999")
   - USPS: 20 to 22 digits (e.g., "9405511899564198498640")
   - Often appears after labels like "Tracking Number:", "Tracking #:", "Tracking ID:", "Track #:"
4. status_description: A brief verbatim quote from the email that confirms the status (max 200 chars).
5. is_po_related: Set to TRUE only if this email clearly communicates a PO status change. Set to FALSE if it's just a marketing email, invoice, general inquiry, or has no PO reference.

Return null for any fields you cannot find. Do NOT make up data.
"""


class POTrackingService:
    """
    Service for processing incoming vendor emails and auto-updating PO statuses.

    Two extraction paths:
    - PDF attachment: Uses existing InvoiceExtractionService for PO code extraction
    - Text-only: Uses GPT-4o-mini for PO code + status extraction from email body

    E1 Augmentation:
    - Tracking-only fallback: when no PO code is found, carrier regex extracts
      the tracking number and context-matches to the vendor's single open PO
    - Auto-creates TaskComment on matched task and receiving task for Katie
    - Creates unmatchable tracking badge for Jana when tracking can't be matched
    """

    def __init__(self):
        api_key = getattr(settings, "OPENAI_API_KEY", None)
        if not api_key:
            raise ValueError("OPENAI_API_KEY not configured.")
        self.client = get_openai_client()
        self.model = "gpt-4o-mini"

    # ------------------------------------------------------------------
    # Vendor verification
    # ------------------------------------------------------------------

    def verify_vendor(self, sender_email: str) -> Optional[Vendor]:
        """
        Check if sender email matches a registered vendor.

        Matches against Vendor.email and Vendor.primary_contact_email (case-insensitive).
        """
        if not sender_email:
            return None

        return Vendor.objects.filter(
            Q(email__iexact=sender_email) | Q(primary_contact_email__iexact=sender_email),
            is_active=True,
        ).first()

    # ------------------------------------------------------------------
    # Extraction
    # ------------------------------------------------------------------

    @trace_llm_operation("extract_po_from_text", "po_tracking", default_provider="openai", default_model="gpt-4o-mini")
    def extract_po_from_text(
        self, subject: str, body_text: str
    ) -> VendorEmailStatusUpdate:
        """
        Extract PO tracking information from email body text using GPT-4o-mini.

        Falls back to regex-based PO code extraction if LLM returns no po_code.
        """
        combined_text = f"Subject: {subject}\n\nBody: {body_text[:3000]}"

        try:
            response = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=[
                    {"role": "system", "content": PO_EXTRACTION_SYSTEM_PROMPT},
                    {"role": "user", "content": combined_text},
                ],
                response_format=VendorEmailStatusUpdate,
                temperature=0.0,
            )

            extracted = response.choices[0].message.parsed

            if not extracted.po_code and combined_text:
                extracted.po_code = extract_po_code_from_text(combined_text)

            return extracted

        except Exception as e:
            logger.error(f"LLM PO extraction failed: {e}")
            return VendorEmailStatusUpdate(
                po_code=extract_po_code_from_text(combined_text),
                is_po_related=False,
            )

    def extract_po_from_pdf_attachment(self, file_object, filename: str) -> Optional[int]:
        """
        Extract PO code from a PDF attachment using the existing InvoiceExtractionService.

        Returns the numeric PO code, or None if extraction fails.
        """
        from ai_agents.services.invoice_extractor import InvoiceExtractionService

        try:
            extractor = InvoiceExtractionService()
            extracted_data = extractor.extract_from_file_object(file_object, filename)

            metadata = extracted_data.metadata
            fields_to_try = [
                getattr(metadata, "po_number", None),
                metadata.order_number,
                metadata.tracking_number,
                metadata.work_order_number,
            ]

            for field_value in fields_to_try:
                if field_value:
                    po_code = extract_po_code_from_text(field_value)
                    if po_code:
                        return po_code

            return None

        except Exception as e:
            logger.error(f"PDF PO extraction failed: {e}")
            return None

    # ------------------------------------------------------------------
    # PO matching
    # ------------------------------------------------------------------

    def find_po_for_vendor(self, vendor: Vendor, po_code: int) -> Optional[Order]:
        """Find a Purchase Order by vendor and code."""
        return Order.objects.filter(vendor=vendor, code=po_code, is_active=True).first()

    def find_po_by_vendor_context(self, vendor: Vendor) -> Optional[Order]:
        """
        Find a single unambiguous PO from a vendor when no PO code is available.

        Matches POs with status 'placed' or 'accepted' (closest to ordered/in-production).
        Returns the PO only if exactly one match is found (ambiguous → None).
        """
        matching = list(
            Order.objects.filter(
                vendor=vendor,
                status__in=["placed", "accepted"],
                is_active=True,
            ).order_by("-created_at")[:2]
        )

        if len(matching) == 1:
            return matching[0]

        return None

    # ------------------------------------------------------------------
    # Status / tracking update
    # ------------------------------------------------------------------

    def apply_status_update(
        self,
        order: Order,
        new_status: str,
        tracking_number: Optional[str] = None,
        status_description: Optional[str] = None,
    ) -> None:
        """
        Update PO status and optionally tracking number and description.
        clean_status() auto-sets the {status}_at timestamp on save.
        """
        field_updates = ["status"]
        order.status = new_status

        if tracking_number:
            order.tracking_number = tracking_number
            field_updates.append("tracking_number")

        if status_description:
            order.status_description = status_description
            field_updates.append("status_description")

        order.save(update_fields=field_updates)

    # ------------------------------------------------------------------
    # Post-update side effects
    # ------------------------------------------------------------------

    def _resolve_user_by_name(self, name: str):
        """Look up a user by name (case-insensitive contains match). Returns None if not found."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.filter(name__icontains=name, is_active=True).first()
        if not user:
            logger.warning(f"User matching '{name}' not found. Skipping.")
        return user

    def append_task_comment(
        self,
        order: Order,
        tracking_number: Optional[str],
        new_status: str,
        description: Optional[str],
    ) -> None:
        """Create a TaskComment on the PO's linked task with tracking/status info."""
        if not order.task:
            return

        from project.models.task import TaskComment

        parts = [f"📧 Vendor email update — Status: {new_status}"]
        if tracking_number:
            parts.append(f"Tracking: {tracking_number}")
        if description:
            parts.append(description)

        try:
            TaskComment.objects.create(
                task=order.task,
                comment=". ".join(parts),
            )
        except Exception as e:
            logger.warning(f"Failed to create TaskComment on task {order.task_id}: {e}")

    def create_receiving_task(
        self,
        order: Order,
        tracking_number: str,
        sender_name: str,
    ):
        """
        Create a receiving task for Katie:
        "Incoming: {line_summary} from {vendor.name} — tracking {tracking_number}"
        Only created when PO status is in_transit or out_for_delivery.
        Returns the created Task or None.
        """
        from project.models.task import Task

        project = None
        if order.task and order.task.project:
            project = order.task.project
        elif order.sale_order and order.sale_order.project:
            project = order.sale_order.project

        if not project:
            logger.warning(f"No project found for PO {order.code}. Skipping receiving task creation.")
            return None

        katie = self._resolve_user_by_name("Katie")
        if not katie:
            return None

        try:
            task = Task.objects.create(
                project=project,
                name=f"Incoming: {order.line_summary()} from {order.vendor.name} — tracking {tracking_number}",
                description=f"Auto-created from vendor email from {sender_name}. PO {order.code}.",
                assignee=katie,
                status="pending",
                priority=3,
            )
            logger.info(f"Created receiving task #{task.id} for PO {order.code}")
            return task
        except Exception as e:
            logger.warning(f"Failed to create receiving task for PO {order.code}: {e}")
            return None

    def create_unmatched_tracking_badge(
        self,
        vendor: Vendor,
        tracking_number: str,
        email_id: int,
    ) -> None:
        """
        Create a WARNING badge on the Vendor for Jana when a tracking number
        is received but cannot be matched to any PO.

        Deduplicates: resolves any previously open badge with the same rule_key.
        """
        from django.utils import timezone as tz
        from ai_agents.models import Badge, BadgeType

        jana = self._resolve_user_by_name("Jana")
        if not jana:
            return

        ct = ContentType.objects.get_for_model(vendor)
        rule_key = "po_vendor_tracking_unmatched"

        Badge.objects.filter(
            content_type=ct,
            object_id=vendor.pk,
            rule_key=rule_key,
            resolved_at__isnull=True,
        ).update(
            resolved_at=tz.now(),
            resolution_method="auto",
            resolution_note="Re-evaluated on new tracking email.",
        )

        Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ct,
            object_id=vendor.pk,
            description=(
                f"Tracking: {tracking_number} from {vendor.name}. "
                f"Could not match to a PO. Source: email #{email_id}."
            ),
            rule_key=rule_key,
            owner=jana,
        )

        logger.info(
            f"Created unmatchable tracking badge for vendor {vendor.name}"
            f" (tracking: {tracking_number}, email: {email_id})"
        )

    # ------------------------------------------------------------------
    # E1 tracking-only fallback
    # ------------------------------------------------------------------

    def _process_tracking_fallback(
        self,
        gmail_email,
        vendor: Vendor,
        body_text: str,
        llm_tracking_number: Optional[str],
    ) -> dict:
        """
        E1 fallback: no PO code found, but a tracking number exists.
        Try to match by vendor context (single open PO), or create a Jana badge.
        """
        tracking_number = llm_tracking_number or extract_tracking_number_from_text(body_text)
        if not tracking_number:
            return {
                "status": "not_po_related",
                "message": "Email does not appear to contain a PO status update or tracking number",
            }

        order = self.find_po_by_vendor_context(vendor)
        if not order:
            self.create_unmatched_tracking_badge(vendor, tracking_number, gmail_email.id)
            return {
                "status": "tracking_unmatched",
                "badge_created": True,
                "vendor_name": vendor.name,
                "tracking_number": tracking_number,
                "message": f"Tracking number {tracking_number} from {vendor.name} could not be matched to a PO. Badge created.",
            }

        old_status = order.status
        self.apply_status_update(
            order, "in_transit", tracking_number, "Tracking extracted from vendor email"
        )

        self.append_task_comment(order, tracking_number, "in_transit", None)
        receiving_task = self.create_receiving_task(
            order, tracking_number, gmail_email.sender_name or vendor.name
        )

        logger.info(
            f"PO {order.code} tracking-only update via email #{gmail_email.id}: "
            f"{old_status} -> in_transit (vendor: {vendor.name}, tracking: {tracking_number})"
        )

        return {
            "status": "updated_tracking_only",
            "po_id": order.id,
            "po_code": order.code,
            "vendor_name": vendor.name,
            "old_status": old_status,
            "new_status": "in_transit",
            "tracking_number": tracking_number,
            "receiving_task_created": receiving_task is not None,
            "message": f"PO {order.code} tracking-only update: {old_status} -> in_transit",
        }

    # ------------------------------------------------------------------
    # Orchestrator
    # ------------------------------------------------------------------

    def process_email(self, gmail_email) -> dict:
        """
        Orchestrate the full PO tracking pipeline for a single GmailEmail.

        Flow:
        1. Verify vendor
        2. Extract PO code + tracking from PDF (if any) and LLM text extraction
        3. If PO code found → match to PO → update status + tracking → comment + receiving task
        4. If no PO code but tracking found → E1 fallback (context match or Jana badge)
        5. Idempotency: skip if status unchanged
        """
        from integration.services.gmail_attachment_service import GmailAttachmentService

        sender_email = gmail_email.sender_email or ""

        vendor = self.verify_vendor(sender_email)
        if not vendor:
            return {
                "status": "not_a_vendor",
                "message": f"Sender {sender_email} is not a registered vendor",
            }

        po_code = None
        detected_status = None
        tracking_number = None
        status_description = None

        body_text = gmail_email.body_text or gmail_email.body_html or ""
        subject = gmail_email.subject or ""

        attachment_meta = gmail_email.attachments_metadata or []
        pdf_asset_ids = [
            a["asset_id"]
            for a in attachment_meta
            if a.get("asset_id")
            and (
                a.get("mime_type") == "application/pdf"
                or a.get("filename", "").lower().endswith(".pdf")
            )
        ]

        if pdf_asset_ids:
            pdf_files = GmailAttachmentService.get_pdf_file_objects_from_assets(pdf_asset_ids)
            for pdf_file in pdf_files:
                po_code = self.extract_po_from_pdf_attachment(
                    pdf_file, pdf_file.name or "attachment.pdf"
                )
                if po_code:
                    break

        extracted = self.extract_po_from_text(subject, body_text)
        if po_code is None:
            po_code = extracted.po_code
        if not detected_status:
            detected_status = extracted.detected_status
        if not tracking_number:
            tracking_number = extracted.tracking_number

        tracking_number = tracking_number or extract_tracking_number_from_text(body_text)

        if tracking_number and not po_code:
            return self._process_tracking_fallback(
                gmail_email, vendor, body_text, tracking_number
            )

        if not po_code:
            return {
                "status": "no_po_code_found",
                "message": f"Could not extract PO code from email {gmail_email.id}",
            }

        order = self.find_po_for_vendor(vendor, po_code)
        if not order:
            if tracking_number:
                return self._process_tracking_fallback(
                    gmail_email, vendor, body_text, tracking_number
                )
            return {
                "status": "no_po_match",
                "message": f"No PO found for vendor '{vendor.name}' with code {po_code}",
            }

        if tracking_number and not detected_status:
            detected_status = "in_transit"

        if not detected_status:
            return {
                "status": "no_status_detected",
                "message": f"PO code {po_code} found for vendor '{vendor.name}' but no status detected in email",
                "po_code": po_code,
                "vendor_name": vendor.name,
            }

        valid_statuses = {choice.value for choice in OrderStatusChoices}
        if detected_status not in valid_statuses:
            return {
                "status": "invalid_status",
                "message": f"Detected status '{detected_status}' is not a valid PO status",
                "po_code": po_code,
                "vendor_name": vendor.name,
            }

        if detected_status == order.status:
            return {
                "status": "skipped",
                "reason": "status_unchanged",
                "message": f"PO {order.code} already has status '{order.status}'",
                "po_code": po_code,
                "vendor_name": vendor.name,
                "current_status": order.status,
            }

        old_status = order.status
        self.apply_status_update(order, detected_status, tracking_number, status_description)
        self.append_task_comment(order, tracking_number, detected_status, status_description)

        receiving_task = None
        if detected_status in ("in_transit", "out_for_delivery") and tracking_number:
            receiving_task = self.create_receiving_task(
                order, tracking_number, gmail_email.sender_name or vendor.name
            )

        logger.info(
            f"PO {order.code} status updated via email #{gmail_email.id}: "
            f"{old_status} -> {detected_status} (vendor: {vendor.name})"
        )

        return {
            "status": "updated",
            "po_id": order.id,
            "po_code": order.code,
            "vendor_name": vendor.name,
            "old_status": old_status,
            "new_status": detected_status,
            "tracking_number": order.tracking_number if tracking_number else None,
            "receiving_task_created": receiving_task is not None,
            "message": f"PO {order.code} status updated: {old_status} -> {detected_status}",
        }
