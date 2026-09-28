"""
Project Creation Service

Shared service for creating projects from AI conversation data.
Used by both BusinessAssistantConsumer and ProfessionalChatbotConsumer.

Extracts structured data from conversation messages using LLM,
generates an HTML brief, and persists the project to the database.
"""

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Optional

logger = logging.getLogger(__name__)

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from ai_agents.schemas.comprehensive_extraction import ComprehensiveProjectExtraction
from ai_agents.observability.invoke import invoke_with_trace
from project.pdf_branding import LFB_COMPANY_ADDRESS

GENERIC_UPLOAD_PROMPT_MESSAGE = (
    "Would you like to upload any reference files or images for this project?"
)
DESIGN_UPLOAD_PROMPT_MESSAGE = (
    "Would you like to upload your design file or logo for this project? "
    "You can skip this step and add files later if you prefer."
)


def build_upload_prompt_payload(
    project_id: int,
    *,
    project_code: Optional[str] = None,
    client_has_design_file: bool = False,
) -> dict[str, Any]:
    """WS upload_prompt payload after project_created."""
    payload: dict[str, Any] = {
        "project_id": project_id,
        "content_type": "project.project",
        "message": (
            DESIGN_UPLOAD_PROMPT_MESSAGE
            if client_has_design_file
            else GENERIC_UPLOAD_PROMPT_MESSAGE
        ),
    }
    if project_code:
        payload["project_code"] = project_code
    if client_has_design_file:
        payload["purpose"] = "design_artwork"
    return payload


class ProjectCreationService:
    """
    Stateless service for creating projects from AI conversation data.

    Usage:
        service = ProjectCreationService(llm)
        result = service.create_from_conversation(messages, user)
        # result = {"project_id": 123, "project_code": "1001"}
    """

    def __init__(self, llm):
        """
        Args:
            llm: A LangChain LLM instance (e.g., ChatOpenAI) for extraction and brief generation.
        """
        self.llm = llm

    def create_from_conversation(
        self,
        messages: list,
        user,
        client_id: Optional[int] = None,
    ) -> dict:
        """
        Main entry point: extract project data from conversation and create in DB.

        Args:
            messages: List of LangChain message objects from the conversation.
            user: The Django user creating the project.
            client_id: Optional client user ID to associate with the project.

        Returns:
            dict with "project_id" and "project_code", or raises on failure.
        """
        conversation_text = self._format_conversation(messages)
        if not conversation_text:
            raise ValueError("No conversation messages to extract from")

        # Step 1: Extract structured data
        extracted = self._extract_project_data(messages, conversation_text)

        logger.info(
            "Extracted: %s | Type: %s (ID: %s) | Category: %s | "
            "Merchandise: %s (%d items) | Deadline: %s | Delivery: %s (ID: %s)",
            extracted.project_name, extracted.work_type_name, extracted.work_type_id,
            extracted.work_type_category, extracted.is_merchandise,
            len(extracted.merchandise_items), extracted.deadline_mentioned,
            extracted.delivery_method_mentioned, extracted.delivery_method_id,
        )

        # Step 2: Generate HTML brief
        html_brief = self._generate_html_brief(extracted, conversation_text)

        # Step 3: Generate short description
        description = self._generate_description(extracted)

        # Step 4: Save to database
        project = self._save_project(extracted, html_brief, description, user, client_id)

        logger.info("Project created: %s (ID: %s)", project.code, project.id)

        return {
            "project_id": project.id,
            "project_code": project.code,
            "project_name": project.name,
            "client_has_design_file": extracted.client_has_design_file,
        }

    # -------------------------------------------------------------------------
    # Extraction
    # -------------------------------------------------------------------------

    def _extract_project_data(
        self, messages: list, conversation_text: str
    ) -> ComprehensiveProjectExtraction:
        """Use LLM with structured output to extract all project info."""
        today = date.today()

        extraction_prompt = f"""Analyze this conversation and extract ALL project information accurately.

**IMPORTANT - Today's date is: {today.strftime("%B %d, %Y")} ({today.strftime("%Y-%m-%d")})**

Conversation:
{conversation_text}

EXTRACT ALL OF THE FOLLOWING (if mentioned):

**Basic Information:**
- project_name: The name/title of the project
- work_type_name: EXACT name from the tool result when agent called get_work_types
- work_type_id: Look in the TOOL RESULT from get_work_types call - find the ID field for the selected work type
- work_type_category: design, merchandise, or digital
- short_description: Brief 1-2 sentence summary
- detailed_requirements: ALL specific requirements, quantities, specifications

**IMPORTANT**: IDs are in TOOL CALL RESULTS, not in the conversation text.

**Timeline:**
- deadline_mentioned: CONVERT relative dates to absolute dates! If they say "tomorrow", write "{(today + timedelta(days=1)).strftime('%B %d, %Y')}". If they say "next week", write a specific date 7 days from today. ALWAYS provide absolute dates in format "Month DD, YYYY".
- urgency_level: urgent/high/medium/low

**For Merchandise/Apparel Projects:**
- is_merchandise: true if it's apparel, promotional items, physical products
- merchandise_items: List each item with item_name, item_id, quantity, sizes, brand_preference, decoration_method, decoration_method_id, design_details

**Delivery Information:**
- delivery_method_mentioned: EXACT name from the tool result
- delivery_method_id: ID from get_delivery_methods tool result
- delivery_date_mentioned: CONVERT to absolute date
- needs_shipping_address: true ONLY if the client chose a delivery method where requires_address is true (from get_delivery_methods). false for pickup (e.g. "I will pickup") and digital delivery — never true just because the project is merchandise
- shipping_name, shipping_address, shipping_city, shipping_state, shipping_zip (only when needs_shipping_address is true)

**Design Details:**
- style_preferences, target_audience, file_formats_needed
- client_has_design_file: true if the client said they have a design file, logo, or artwork ready to upload; false if they need you to create the design, said "no file", or did not mention having a file

**Client Information (optional):**
- client_name: Client's name if mentioned
- client_email: Client's email if mentioned
- client_identifier: Any client identifier (name, email, phone, or code/ID) if explicitly provided

**Other:**
- special_requirements, budget_mentioned

BE ACCURATE - only extract information that was actually discussed.
For client information, only extract if the user explicitly provided it."""

        llm_with_structure = self.llm.with_structured_output(ComprehensiveProjectExtraction)

        extracted = invoke_with_trace(
            llm_with_structure,
            [
            SystemMessage(
                content="You are a professional project information extraction specialist. "
                "Extract complete, accurate information from conversations."
            ),
            HumanMessage(content=extraction_prompt),
        ],
            operation_name="extract_project_data",
            agent_name="project_creator",
            phase="llm",
            fast=False,
        )
        extracted = self._normalize_delivery_fields(extracted)
        return self._normalize_client_has_design_file(extracted, conversation_text)

    def _normalize_client_has_design_file(
        self,
        extracted: ComprehensiveProjectExtraction,
        conversation_text: str,
    ) -> ComprehensiveProjectExtraction:
        """Align design-file flag with explicit client statements in the transcript."""
        text = conversation_text.lower()
        if re.search(r"\bno\s+file\b", text):
            has_file = False
        elif re.search(r"have a design file", text) or re.search(
            r"have a logo ready", text
        ):
            has_file = True
        elif re.search(
            r"(?:have|got)\s+(?:my\s+)?(?:logo|artwork|design)\s+ready", text
        ) or re.search(r"design file ready", text):
            has_file = True
        else:
            has_file = extracted.client_has_design_file

        if has_file != extracted.client_has_design_file:
            return extracted.model_copy(update={"client_has_design_file": has_file})
        return extracted

    def _normalize_delivery_fields(
        self, extracted: ComprehensiveProjectExtraction
    ) -> ComprehensiveProjectExtraction:
        """Align shipping flags with catalog DeliveryMethod.requires_address."""
        delivery_method = self._resolve_delivery_method(
            extracted.delivery_method_mentioned, extracted.delivery_method_id
        )
        if delivery_method is None:
            return extracted

        updates: dict[str, Any] = {}
        if not delivery_method.requires_address:
            updates["needs_shipping_address"] = False
            updates["shipping_name"] = None
            updates["shipping_address"] = None
            updates["shipping_city"] = None
            updates["shipping_state"] = None
            updates["shipping_zip"] = None
        if not extracted.delivery_method_mentioned:
            updates["delivery_method_mentioned"] = delivery_method.name
        if not extracted.delivery_method_id:
            updates["delivery_method_id"] = delivery_method.id

        if updates:
            return extracted.model_copy(update=updates)
        return extracted

    def _delivery_is_pickup(self, extracted: ComprehensiveProjectExtraction) -> bool:
        delivery_method = self._resolve_delivery_method(
            extracted.delivery_method_mentioned, extracted.delivery_method_id
        )
        return delivery_method is not None and not delivery_method.requires_address

    # -------------------------------------------------------------------------
    # HTML Brief Generation
    # -------------------------------------------------------------------------

    def _generate_html_brief(
        self, extracted: ComprehensiveProjectExtraction, conversation_text: str
    ) -> str:
        """Generate a professional HTML brief document."""
        try:
            merch_table = self._build_merch_section(extracted)
            delivery_section = self._build_delivery_section(extracted)
            design_section = self._build_design_section(extracted)

            brief_prompt = f"""Generate a comprehensive, professional HTML project brief document.

This brief will be used by the project team AND an AI Task Generator to create detailed task breakdowns.
Include ALL specific details with proper HTML formatting.

=== PROJECT OVERVIEW ===
Project Name: {extracted.project_name}
Work Type: {extracted.work_type_name} ({extracted.work_type_category or 'general'})

=== CLIENT REQUEST ===
{extracted.short_description}

=== DETAILED REQUIREMENTS ===
{extracted.detailed_requirements}

=== TIMELINE ===
Deadline: {extracted.deadline_mentioned or 'Not specified'}
Urgency Level: {extracted.urgency_level}
{merch_table}{delivery_section}{design_section}
=== SPECIAL REQUIREMENTS ===
{extracted.special_requirements or 'None specified'}

=== ORIGINAL CONVERSATION (for context) ===
{conversation_text[:4000] if conversation_text else 'No conversation available'}

---

OUTPUT REQUIREMENTS:
1. Output ONLY clean HTML content (no <!DOCTYPE>, <html>, <head>, <body>, <style> tags)
2. Use semantic HTML: <h2>, <h3>, <p>, <ul>, <li>, <strong>, <table>, <tr>, <th>, <td>
3. USE HTML TABLES for product specifications
4. USE BULLET LISTS for requirements
5. Include ALL specific details

REQUIRED SECTIONS:
1. <h2>Executive Summary</h2>
2. <h2>Project Objectives</h2>
3. <h2>Product Specifications</h2> (USE A TABLE)
4. <h2>Design Requirements</h2>
5. <h2>Timeline & Deadlines</h2>
6. <h2>Delivery Information</h2>
7. <h2>Additional Notes</h2>

Generate the complete HTML brief now:"""

            response = invoke_with_trace(
                self.llm,
                [
                    SystemMessage(
                        content="You are a professional project brief writer creating detailed HTML documents. "
                        "Output ONLY clean HTML content (NO DOCTYPE, html, head, body, style tags). "
                        "USE <table> for product specifications. USE <ul>/<li> for requirements."
                    ),
                    HumanMessage(content=brief_prompt),
                ],
                operation_name="generate_project_brief_html",
                agent_name="project_creator",
                phase="llm",
                fast=False,
            )

            html_content = response.content if hasattr(response, "content") else str(response)
            html_content = self._clean_html_content(html_content)

            logger.debug("Generated HTML brief (%d chars)", len(html_content))
            return html_content

        except Exception as e:
            logger.error("Error generating HTML brief: %s", e, exc_info=True)
            return self._generate_fallback_brief(extracted)

    def _build_merch_section(self, extracted: ComprehensiveProjectExtraction) -> str:
        """Build merchandise section text for the brief prompt."""
        if not extracted.is_merchandise or not extracted.merchandise_items:
            return ""

        total_qty = 0
        rows = []
        for item in extracted.merchandise_items:
            qty = item.quantity or 0
            if isinstance(qty, int):
                total_qty += qty
            rows.append(
                f"    Item: {item.item_name}\n"
                f"    Quantity: {qty}\n"
                f"    Sizes: {item.sizes or 'TBD'}\n"
                f"    Brand: {item.brand_preference or 'Not specified'}\n"
                f"    Decoration: {item.decoration_method or 'Not specified'}\n"
                f"    Design Details: {item.design_details or 'Not specified'}"
            )

        return (
            f"\n=== MERCHANDISE SPECIFICATIONS ===\n"
            f"Total Units: {total_qty}\n\nItems:\n"
            + "\n".join(rows)
            + "\n\nIMPORTANT: Generate an HTML TABLE for these items.\n"
        )

    def _build_delivery_section(self, extracted: ComprehensiveProjectExtraction) -> str:
        """Build delivery section text for the brief prompt."""
        if not extracted.delivery_method_mentioned and not extracted.needs_shipping_address:
            return ""

        parts = [
            f"Delivery Method: {extracted.delivery_method_mentioned or 'Not specified'}",
            f"Delivery Date: {extracted.delivery_date_mentioned or 'Not specified'}",
        ]

        if extracted.needs_shipping_address:
            parts.extend([
                f"Recipient: {extracted.shipping_name or 'Not specified'}",
                f"Address: {extracted.shipping_address or 'Not specified'}",
                f"City: {extracted.shipping_city or 'Not specified'}",
                f"State: {extracted.shipping_state or 'Not specified'}",
                f"ZIP: {extracted.shipping_zip or 'Not specified'}",
            ])
        elif self._delivery_is_pickup(extracted):
            parts.append(f"Pickup location: {LFB_COMPANY_ADDRESS}")

        return f"\n=== DELIVERY INFORMATION ===\n" + "\n".join(parts) + "\n"

    def _build_design_section(self, extracted: ComprehensiveProjectExtraction) -> str:
        """Build design section text for the brief prompt."""
        if not any([extracted.style_preferences, extracted.target_audience, extracted.file_formats_needed]):
            return ""

        parts = []
        if extracted.style_preferences:
            parts.append(f"Style/Colors: {extracted.style_preferences}")
        if extracted.target_audience:
            parts.append(f"Target Audience: {extracted.target_audience}")
        if extracted.file_formats_needed:
            parts.append(f"File Formats Needed: {extracted.file_formats_needed}")

        return f"\n=== DESIGN PREFERENCES ===\n" + "\n".join(parts) + "\n"

    # -------------------------------------------------------------------------
    # Description Generation
    # -------------------------------------------------------------------------

    def _generate_description(self, extracted: ComprehensiveProjectExtraction) -> str:
        """Generate a short plain-text project description (2-4 sentences)."""
        try:
            total_qty = ""
            if extracted.is_merchandise and extracted.merchandise_items:
                qty_sum = sum(
                    item.quantity
                    for item in extracted.merchandise_items
                    if item.quantity and isinstance(item.quantity, int)
                )
                if qty_sum > 0:
                    items = [item.item_name for item in extracted.merchandise_items]
                    total_qty = f" ({qty_sum} {', '.join(set(items))})"

            # Include extracted top-level extras so they don't get lost.
            # The model has no dedicated columns for these, so they live in
            # the description text (and again in the HTML brief).
            extras_lines = []
            if extracted.color_preferences:
                extras_lines.append(f"Colors: {extracted.color_preferences}")
            if extracted.purpose_or_goal:
                extras_lines.append(f"Purpose: {extracted.purpose_or_goal}")
            if extracted.special_requirements:
                extras_lines.append(f"Requirements: {extracted.special_requirements}")
            extras_block = "\n".join(extras_lines)

            prompt = (
                f"Write a SHORT, SIMPLE project description in 2-4 sentences.\n\n"
                f"Project: {extracted.project_name}\n"
                f"Type: {extracted.work_type_name}\n"
                f"Request: {extracted.short_description}\n"
                f"Deadline: {extracted.deadline_mentioned or 'Not specified'}\n"
                f"Priority: {extracted.urgency_level}{total_qty}\n"
                + (f"{extras_block}\n" if extras_block else "")
                + "\nWrite a brief plain text summary (2-4 sentences only). "
                "Mention any colors, purpose, and special requirements naturally. "
                "No bullet points, no formatting."
            )

            response = invoke_with_trace(
                self.llm,
                [
                    SystemMessage(content="Write a brief 2-4 sentence project summary. Plain text only."),
                    HumanMessage(content=prompt),
                ],
                operation_name="generate_project_description",
                agent_name="project_creator",
                phase="llm",
                fast=False,
            )

            description = response.content if hasattr(response, "content") else str(response)
            description = description.replace("**", "").replace("*", "").strip()
            return description

        except Exception as e:
            logger.error("Error generating description: %s", e)
            return extracted.short_description or f"Project request for {extracted.work_type_name}"

    # -------------------------------------------------------------------------
    # Database Persistence
    # -------------------------------------------------------------------------

    def _save_project(
        self,
        extracted: ComprehensiveProjectExtraction,
        html_brief: str,
        description: str,
        user,
        client_id: Optional[int] = None,
    ):
        """Create Project record and related merchandise items in database."""
        from project.models import Project

        # Resolve work type
        work_type = self._resolve_work_type(
            extracted.work_type_name, extracted.work_type_id, extracted.is_merchandise
        )

        # Parse deadline
        desired_due_date = self._parse_deadline(
            extracted.deadline_mentioned, extracted.urgency_level
        )

        # Map urgency to priority
        priority_map = {"urgent": 1, "high": 2, "medium": 3, "low": 4}
        priority = priority_map.get(extracted.urgency_level.lower(), 3)

        # Resolve delivery method
        delivery_method = self._resolve_delivery_method(
            extracted.delivery_method_mentioned, extracted.delivery_method_id
        )

        # Build project data
        project_data = {
            "name": extracted.project_name,
            "description": description,
            "brief": html_brief,
            "work_type": work_type,
            "priority": priority,
            "desired_due_date": desired_due_date,
            "delivery_method": delivery_method,
        }

        # Set client - use explicit client_id, or resolve from extracted conversation data
        if client_id:
            project_data["client_id"] = client_id
        else:
            resolved_client = self._resolve_client(extracted)
            if resolved_client:
                project_data["client"] = resolved_client

        # Add shipping info
        if extracted.needs_shipping_address:
            project_data.update({
                "ship_to_name": extracted.shipping_name or "",
                "ship_to_address": extracted.shipping_address or "",
                "ship_to_city": extracted.shipping_city or "",
                "ship_to_state": extracted.shipping_state or "",
                "ship_to_zip": extracted.shipping_zip or "",
            })

        project = Project.objects.create(**project_data)

        # Create merchandise items
        if extracted.is_merchandise and extracted.merchandise_items:
            self._create_merchandise_items(project, extracted.merchandise_items, work_type)

        return project

    def _create_merchandise_items(self, project, merch_items_data, work_type):
        """Create ProjectMerchItem records for each merchandise item."""
        from project.models import ProjectMerchItem, MerchItem, DecorationMethod

        for item_data in merch_items_data:
            try:
                # Resolve merch item - prefer ID, fallback to name
                merch_item = None
                if item_data.item_id:
                    merch_item = MerchItem.objects.filter(
                        id=item_data.item_id, is_active=True
                    ).first()

                if not merch_item:
                    merch_item = MerchItem.objects.filter(
                        name__icontains=item_data.item_name, is_active=True
                    ).first()

                if not merch_item and work_type:
                    merch_item = MerchItem.objects.filter(
                        work_type=work_type, is_active=True
                    ).first()

                if not merch_item:
                    logger.warning("Could not find merch item: %s", item_data.item_name)
                    continue

                # Resolve decoration method - prefer ID, fallback to name
                decoration_method = None
                if item_data.decoration_method_id:
                    decoration_method = DecorationMethod.objects.filter(
                        id=item_data.decoration_method_id, is_active=True
                    ).first()

                if not decoration_method and item_data.decoration_method:
                    decoration_method = DecorationMethod.objects.filter(
                        name__icontains=item_data.decoration_method, is_active=True
                    ).first()

                # ProjectMerchItem has no `quantity`, `design_details`, or
                # `additional_notes` columns. Pack everything we extracted into
                # the existing `sizes` text field so nothing is lost. Format:
                #   "Total: 400. Sizes: 50 S, 100 M, ...
                #    Design: <details>. Notes: <notes>."
                size_parts = []
                if item_data.quantity:
                    size_parts.append(f"Total: {item_data.quantity}")
                if item_data.sizes:
                    size_parts.append(f"Sizes: {item_data.sizes}")
                if item_data.design_details:
                    size_parts.append(f"Design: {item_data.design_details}")
                if item_data.additional_notes:
                    size_parts.append(f"Notes: {item_data.additional_notes}")
                sizes_field = ". ".join(size_parts)

                ProjectMerchItem.objects.create(
                    project=project,
                    merch_item=merch_item,
                    brand=item_data.brand_preference or "",
                    sizes=sizes_field,
                    decoration_method=decoration_method,
                )
                logger.debug(
                    "Added merch item: %s (qty: %s, packed into sizes)",
                    item_data.item_name,
                    item_data.quantity,
                )

            except Exception as e:
                logger.error("Error creating merch item %s: %s", item_data.item_name, e, exc_info=True)

    # -------------------------------------------------------------------------
    # Resolution Helpers
    # -------------------------------------------------------------------------

    def _resolve_work_type(self, name: str, work_type_id: Optional[int], is_merchandise: bool):
        """Resolve work type by ID first, then by name matching."""
        from project.models import WorkType

        # Try by ID first
        if work_type_id:
            wt = WorkType.objects.filter(id=work_type_id, is_active=True).first()
            if wt:
                logger.debug("Work type by ID=%s: %s", work_type_id, wt.name)
                return wt

        if not name:
            return None

        # Fuzzy name mapping
        work_type_mapping = {
            "t-shirt": "Apparel", "tshirt": "Apparel", "shirt": "Apparel",
            "hoodie": "Apparel", "jacket": "Apparel", "cap": "Apparel",
            "hat": "Apparel", "apparel": "Apparel", "clothing": "Apparel",
            "merchandise": "Apparel",
            "mug": "Promotional Items", "pen": "Promotional Items",
            "promotional": "Promotional Items", "promo": "Promotional Items",
            "swag": "Promotional Items",
            "logo": "Logo Design", "brand": "Logo Design", "branding": "Logo Design",
            "flyer": "Print Design", "poster": "Print Design", "brochure": "Print Design",
            "banner": "Print Design", "print": "Print Design",
            "business card": "Print Design", "card": "Print Design",
            "social": "Social Graphics", "instagram": "Social Graphics",
            "facebook": "Social Graphics",
            "web asset": "Web Assets", "web graphic": "Web Assets",
            "website": "Website", "web design": "Website", "landing page": "Website",
            "email": "Email Template", "newsletter": "Email Template",
            "sign": "Signage", "signage": "Signage",
            "packaging": "Packaging", "box": "Packaging", "label": "Packaging",
            "presentation": "Presentation", "powerpoint": "Presentation",
            "slides": "Presentation",
        }

        name_lower = name.lower()
        matched_name = None
        for term, wt_name in work_type_mapping.items():
            if term in name_lower:
                matched_name = wt_name
                break

        if is_merchandise and not matched_name:
            matched_name = "Apparel"

        if matched_name:
            wt = WorkType.objects.filter(name__iexact=matched_name, is_active=True).first()
            if wt:
                logger.debug("Work type by mapping '%s' -> %s", name, wt.name)
                return wt

        # Direct match fallback
        wt = WorkType.objects.filter(name__icontains=name, is_active=True).first()
        if wt:
            logger.debug("Work type by direct match: %s", wt.name)
        else:
            logger.warning("Could not resolve work type: '%s'", name)
        return wt

    def _resolve_delivery_method(self, name: Optional[str], delivery_method_id: Optional[int]):
        """Resolve delivery method by ID first, then by name matching."""
        from project.models import DeliveryMethod

        # Try by ID first
        if delivery_method_id:
            dm = DeliveryMethod.objects.filter(id=delivery_method_id, is_active=True).first()
            if dm:
                logger.debug("Delivery method by ID=%s: %s", delivery_method_id, dm.name)
                return dm

        if not name:
            return None

        # Direct match
        dm = DeliveryMethod.objects.filter(name__icontains=name, is_active=True).first()
        if dm:
            return dm

        # Keyword-based matching
        name_lower = name.lower()
        shipping_keywords = ["shipping", "ship", "deliver", "mail", "send", "fedex", "ups", "usps"]
        if any(kw in name_lower for kw in shipping_keywords):
            dm = DeliveryMethod.objects.filter(is_active=True).first()
            if dm:
                logger.debug("Delivery method by keyword '%s' -> %s", name, dm.name)
                return dm

        if "pickup" in name_lower or "pick up" in name_lower:
            dm = DeliveryMethod.objects.filter(name__icontains="pickup", is_active=True).first()
            if dm:
                return dm

        logger.warning("Could not resolve delivery method: '%s'", name)
        return None

    def _resolve_client(self, extracted: ComprehensiveProjectExtraction):
        """
        Resolve a client from extracted conversation data.

        Looks up by: client_identifier > client_email > client_name.
        Uses the same fallback strategy as GetClientDetailsTool:
        ID -> email -> code -> name.

        Returns a User with role=CLIENT, or None.
        """
        from django.db.models import Q
        from user.constants import UserRoleChoices
        from user.models import User

        # Determine what to search for
        identifier = (
            extracted.client_identifier
            or extracted.client_email
            or extracted.client_name
        )

        if not identifier:
            return None

        identifier = identifier.strip()
        base_qs = User.objects.filter(role=UserRoleChoices.CLIENT)

        # Try as numeric ID
        try:
            client_id = int(identifier)
            client = base_qs.filter(id=client_id).first()
            if client:
                logger.debug("Client by ID=%s: %s", client_id, client.name)
                return client
        except (ValueError, TypeError):
            pass

        # Try as email (exact, case-insensitive)
        client = base_qs.filter(email__iexact=identifier).first()
        if client:
            logger.debug("Client by email: %s", client.name)
            return client

        # Try as client code
        client = base_qs.filter(code__iexact=identifier).first()
        if client:
            logger.debug("Client by code: %s", client.name)
            return client

        # Try as name (partial match)
        clients = base_qs.filter(
            Q(name__icontains=identifier)
            | Q(client_profile__company_name__icontains=identifier)
        )
        if clients.count() == 1:
            client = clients.first()
            logger.debug("Client by name '%s': %s", identifier, client.name)
            return client
        elif clients.count() > 1:
            names = ", ".join(c.name for c in clients[:5])
            logger.warning("Multiple clients match '%s': %s. Using first match.", identifier, names)
            return clients.first()

        logger.warning("Could not resolve client: '%s'", identifier)
        return None

    def _parse_deadline(self, deadline_text: Optional[str], urgency_level: str) -> Optional[date]:
        """Parse deadline with multiple strategies: relative, absolute, urgency fallback."""
        if not deadline_text:
            return None

        today = date.today()

        # Strategy 1: Relative date parsing
        parsed = self._parse_relative_date(deadline_text)
        if parsed:
            logger.debug("Parsed relative date '%s' -> %s", deadline_text, parsed)
            return parsed

        # Strategy 2: Absolute date parsing
        try:
            import dateutil.parser
            parsed_dt = dateutil.parser.parse(deadline_text, fuzzy=True, default=datetime.now())
            result = parsed_dt.date()
            logger.debug("Parsed absolute date '%s' -> %s", deadline_text, result)
            return result
        except Exception:
            pass

        # Strategy 3: Urgency-based fallback
        fallback_days = {"urgent": 3, "high": 7, "medium": 14, "low": 21}
        days = fallback_days.get(urgency_level.lower(), 14)
        result = today + timedelta(days=days)
        logger.debug("Using urgency fallback (%s): %s", urgency_level, result)
        return result

    def _parse_relative_date(self, text: str) -> Optional[date]:
        """Parse relative date expressions like 'tomorrow', 'next week', 'in 2 weeks'."""
        if not text:
            return None

        text_lower = text.lower().strip()
        today = date.today()

        if text_lower in ("tomorrow", "tmr", "tmrw"):
            return today + timedelta(days=1)
        if text_lower in ("day after tomorrow", "2 days"):
            return today + timedelta(days=2)
        if "next week" in text_lower or "1 week" in text_lower:
            return today + timedelta(weeks=1)
        if "2 weeks" in text_lower or "two weeks" in text_lower:
            return today + timedelta(weeks=2)
        if "3 weeks" in text_lower or "three weeks" in text_lower:
            return today + timedelta(weeks=3)
        if "next month" in text_lower or "1 month" in text_lower:
            return today + timedelta(days=30)
        if "2 months" in text_lower or "two months" in text_lower:
            return today + timedelta(days=60)

        # "in X days/weeks/months"
        match = re.search(r"in (\d+) days?", text_lower)
        if match:
            return today + timedelta(days=int(match.group(1)))

        match = re.search(r"in (\d+) weeks?", text_lower)
        if match:
            return today + timedelta(weeks=int(match.group(1)))

        match = re.search(r"in (\d+) months?", text_lower)
        if match:
            return today + timedelta(days=int(match.group(1)) * 30)

        return None

    # -------------------------------------------------------------------------
    # HTML Helpers
    # -------------------------------------------------------------------------

    def _clean_html_content(self, html: str) -> str:
        """Remove full HTML page structure, keep only content wrapped in a div."""
        html = re.sub(r"<!DOCTYPE[^>]*>", "", html, flags=re.IGNORECASE)
        html = re.sub(r"<html[^>]*>", "", html, flags=re.IGNORECASE)
        html = re.sub(r"</html>", "", html, flags=re.IGNORECASE)
        html = re.sub(r"<head>.*?</head>", "", html, flags=re.IGNORECASE | re.DOTALL)
        html = re.sub(r"<body[^>]*>", "", html, flags=re.IGNORECASE)
        html = re.sub(r"</body>", "", html, flags=re.IGNORECASE)
        html = re.sub(r"<style[^>]*>.*?</style>", "", html, flags=re.IGNORECASE | re.DOTALL)
        html = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.IGNORECASE | re.DOTALL)
        html = re.sub(r"```html\s*", "", html)
        html = re.sub(r"```\s*", "", html)
        html = html.strip()

        if not (html.startswith("<div>") or html.startswith("<div ")) or not html.endswith("</div>"):
            html = f"<div>{html}</div>"

        return html

    def _generate_fallback_brief(self, extracted: ComprehensiveProjectExtraction) -> str:
        """Generate fallback brief if LLM fails."""
        merch_html = ""
        if extracted.is_merchandise and extracted.merchandise_items:
            total_qty = sum(
                item.quantity
                for item in extracted.merchandise_items
                if item.quantity and isinstance(item.quantity, int)
            )
            rows = "".join(
                f"<tr><td>{item.item_name}</td><td>{item.quantity or 'TBD'}</td>"
                f"<td>{item.sizes or 'TBD'}</td><td>{item.brand_preference or 'N/A'}</td>"
                f"<td>{item.decoration_method or 'N/A'}</td>"
                f"<td>{item.design_details or 'N/A'}</td></tr>"
                for item in extracted.merchandise_items
            )
            merch_html = (
                f"<h2>Product Specifications</h2>"
                f"<p><strong>Total Units:</strong> {total_qty}</p>"
                f"<table><tr><th>Item</th><th>Qty</th><th>Sizes</th>"
                f"<th>Brand</th><th>Decoration</th><th>Design</th></tr>"
                f"{rows}</table>"
            )

        delivery_html = ""
        if extracted.delivery_method_mentioned or extracted.needs_shipping_address:
            delivery_html = (
                f"<h2>Delivery Information</h2><ul>"
                f"<li><strong>Method:</strong> {extracted.delivery_method_mentioned or 'N/A'}</li>"
                f"<li><strong>Date:</strong> {extracted.delivery_date_mentioned or 'N/A'}</li>"
            )
            if extracted.needs_shipping_address:
                delivery_html += (
                    f"<li><strong>Ship To:</strong> {extracted.shipping_name or 'N/A'}, "
                    f"{extracted.shipping_address or ''}, {extracted.shipping_city or ''}, "
                    f"{extracted.shipping_state or ''} {extracted.shipping_zip or ''}</li>"
                )
            elif self._delivery_is_pickup(extracted):
                delivery_html += (
                    f"<li><strong>Pickup location:</strong> {LFB_COMPANY_ADDRESS}</li>"
                )
            delivery_html += "</ul>"

        return (
            f"<div><h2>Executive Summary</h2><p>{extracted.short_description}</p>"
            f"<h2>Project Details</h2><ul>"
            f"<li><strong>Project:</strong> {extracted.project_name}</li>"
            f"<li><strong>Type:</strong> {extracted.work_type_name}</li>"
            f"<li><strong>Category:</strong> {extracted.work_type_category or 'N/A'}</li></ul>"
            f"<h2>Requirements</h2><p>{extracted.detailed_requirements}</p>"
            f"<h2>Timeline</h2><ul>"
            f"<li><strong>Deadline:</strong> {extracted.deadline_mentioned or 'N/A'}</li>"
            f"<li><strong>Priority:</strong> {extracted.urgency_level}</li></ul>"
            f"{merch_html}{delivery_html}"
            f"<h2>Special Requirements</h2>"
            f"<p>{extracted.special_requirements or 'None specified'}</p></div>"
        )

    # -------------------------------------------------------------------------
    # Message Formatting
    # -------------------------------------------------------------------------

    def _format_conversation(self, messages: list) -> str:
        """Format LangChain messages into readable conversation text for extraction."""
        formatted = []

        for msg in messages:
            content = ""
            role = "User"

            if isinstance(msg, BaseMessage):
                if isinstance(msg, SystemMessage):
                    continue
                if isinstance(msg, ToolMessage):
                    continue
                role = "User" if isinstance(msg, HumanMessage) else "Assistant"
                content = msg.content if hasattr(msg, "content") else ""
            elif isinstance(msg, dict):
                msg_type = msg.get("_type", msg.get("type", msg.get("role", "")))
                if msg_type in ("SystemMessage", "system"):
                    continue
                if msg_type in ("HumanMessage", "human", "user"):
                    role = "User"
                elif msg_type in ("AIMessage", "ai", "assistant"):
                    role = "Assistant"
                content = msg.get("content", "")
            elif hasattr(msg, "type"):
                if msg.type == "system":
                    continue
                role = "User" if msg.type in ("human", "user") else "Assistant"
                content = msg.content if hasattr(msg, "content") else ""

            if content and isinstance(content, str):
                clean = content.replace("READY_TO_CREATE_PROJECT", "").strip()
                if clean:
                    formatted.append(f"{role}: {clean}")

        return "\n\n".join(formatted)
