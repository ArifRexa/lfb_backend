"""
Quote Management Tools for AI Agents.

Provides tools for:
- Searching quotes by code, client, status
- Getting quote details with line items
- Creating new quotes in draft status
- Updating quotes and line items
- Managing quote lifecycle (send, approve, reject, convert)
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q

from app.utils import as_money
from quoting.models import Quote, QuoteLineItem, QuoteServiceLine, PricingRule, QuoteStatusChoices
from user.models import User
from user.constants import UserRoleChoices
from ai_agents.tools._scope import (
    get_acting_user,
    scope_queryset_for_user,
    client_must,
    client_owns,
    is_client,
)


# =============================================================================
# QUOTE SEARCH & QUERY TOOLS
# =============================================================================


class SearchQuotesInput(BaseModel):
    """Input schema for SearchQuotesTool."""

    query: str = Field(
        default="",
        description="Search query - quote code, title, or client name. Pass '' to list all."
    )
    status: Optional[str] = Field(
        default=None,
        description="Filter by status: draft, pending_review, sent, revision_requested, approved, rejected, expired, converted"
    )
    limit: int = Field(default=10, description="Maximum results to return (default 10)")


class SearchQuotesTool(BaseTool):
    """
    Search for quotes by code, title, or client name.
    Use this to find quotes when user provides partial information.
    """

    name: str = "search_quotes"
    description: str = """
    Search for quotes by code, title, or client name.
    Returns a concise list of matching quotes (max 10).
    Use this when user asks to find a quote or mentions quote info.
    """
    args_schema: Type[BaseModel] = SearchQuotesInput

    def _run(self, query: str = "", status: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_quotes_sync(query, status, min(limit, 20))

    async def _arun(self, query: str = "", status: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_quotes_sync)(query, status, min(limit, 20))

    def _search_quotes_sync(self, query: str = "", status: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        """Execute quote search."""
        queryset = Quote.objects.select_related('client', 'project', 'prepared_by')
        queryset = scope_queryset_for_user(queryset, client_path="client")

        # Build search query
        search_q = (
            Q(code__icontains=query) |
            Q(title__icontains=query) |
            Q(client__name__icontains=query)
        )
        queryset = queryset.filter(search_q)

        # Filter by status if provided
        if status:
            queryset = queryset.filter(status=status)

        total = queryset.count()

        quotes = []
        for quote in queryset.order_by("-created_at")[:limit]:
            quotes.append({
                "id": quote.id,
                "code": quote.code,
                "title": quote.title or "Untitled Quote",
                "client_name": quote.client.name if quote.client else "N/A",
                "client_id": quote.client.id if quote.client else None,
                "status": quote.status,
                "total": str(quote.total),
                "quote_date": str(quote.quote_date) if quote.quote_date else None,
                "expiry_date": str(quote.expiry_date) if quote.expiry_date else None,
                "version": quote.version,
                "item_count": quote.line_items.count(),
            })

        if not quotes:
            return {"message": f"No quotes found matching '{query}'", "count": 0}

        return {
            "query": query,
            "total_matches": total,
            "showing": len(quotes),
            "quotes": quotes,
        }


class GetQuoteDetailsInput(BaseModel):
    """Input schema for GetQuoteDetailsTool."""

    quote_identifier: str = Field(
        description="Quote ID or code to look up"
    )


class GetQuoteDetailsTool(BaseTool):
    """
    Get detailed information about a specific quote including all line items.
    Returns: Quote info, line items, service lines, financial summary.
    """

    name: str = "get_quote_details"
    description: str = """
    Get full details of a specific quote by ID or code.
    Returns: Quote info, client, project, line items, service lines,
    and financial breakdown (subtotal, shipping, tax, total).
    """
    args_schema: Type[BaseModel] = GetQuoteDetailsInput

    def _run(self, quote_identifier: str) -> Dict[str, Any]:
        return self._get_quote_details_sync(quote_identifier)

    async def _arun(self, quote_identifier: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_quote_details_sync)(quote_identifier)

    def _get_quote_details_sync(self, quote_identifier: str) -> Dict[str, Any]:
        """Execute quote details lookup."""
        # Try to parse as ID first
        try:
            quote_id = int(quote_identifier)
            quote = Quote.objects.select_related(
                'client', 'project', 'prepared_by', 'ship_to_address'
            ).prefetch_related(
                'line_items__product', 'line_items__vendor', 'line_items__pricing_rule',
                'service_lines__vendor_service'
            ).get(pk=quote_id)
        except (ValueError, Quote.DoesNotExist):
            # Try by code
            try:
                quote = Quote.objects.select_related(
                    'client', 'project', 'prepared_by', 'ship_to_address'
                ).prefetch_related(
                    'line_items__product', 'line_items__vendor', 'line_items__pricing_rule',
                    'service_lines__vendor_service'
                ).get(code__iexact=quote_identifier)
            except Quote.DoesNotExist:
                return {"error": "Quote not found", "identifier": quote_identifier}

        # Ownership check for CLIENT users
        denied = client_owns(quote, client_path="client")
        if denied:
            return {"error": denied}

        acting_user = get_acting_user()
        client_view = is_client(acting_user)

        # Build line items — hide internal cost fields for clients
        line_items = []
        for li in quote.line_items.all():
            item: Dict[str, Any] = {
                "id": li.id,
                "description": li.description,
                "category": li.category,
                "quantity": li.quantity,
                "color": li.color,
                "size": li.size,
                "client_unit_price": str(li.client_unit_price),
                "line_total": str(li.line_total),
            }
            if not client_view:
                item.update({
                    "sku": li.sku,
                    "blank_cost": str(li.blank_cost) if li.blank_cost else None,
                    "print_cost": str(li.print_cost) if li.print_cost else None,
                    "tagging_cost": str(li.tagging_cost) if li.tagging_cost else None,
                    "decoration_cost": str(li.decoration_cost) if li.decoration_cost else None,
                    "item_cost": str(li.item_cost) if li.item_cost else None,
                    "assembled_cost": str(li.assembled_cost),
                    "is_price_override": li.is_price_override,
                    "override_price": str(li.override_price) if li.override_price else None,
                    "rule_name": li.pricing_rule.name if li.pricing_rule else None,
                })
            line_items.append(item)

        # Build service lines — hide vendor/markup details for clients
        service_lines = []
        for sl in quote.service_lines.all():
            svc: Dict[str, Any] = {
                "id": sl.id,
                "description": sl.description,
                "quantity": sl.quantity,
                "client_rate": str(sl.client_rate),
                "line_total": str(sl.line_total),
            }
            if not client_view:
                svc.update({
                    "vendor_rate": str(sl.vendor_rate),
                    "markup_method": sl.markup_method,
                    "markup_value": str(sl.markup_value),
                    "vendor_service": sl.vendor_service.name if sl.vendor_service else None,
                })
            service_lines.append(svc)

        result: Dict[str, Any] = {
            "id": quote.id,
            "code": quote.code,
            "title": quote.title,
            "status": quote.status,
            "client": {
                "id": quote.client.id,
                "name": quote.client.name,
                "email": quote.client.email,
            } if quote.client else None,
            "project": {
                "id": quote.project.id,
                "name": quote.project.name,
            } if quote.project else None,
            "client_message": quote.client_message,
            "line_items": line_items,
            "service_lines": service_lines,
            "financials": {
                "subtotal": str(quote.subtotal),
                "shipping_estimate": str(quote.shipping_estimate),
                "tax_rate": str(quote.tax_rate),
                "tax_amount": str(quote.tax_amount),
                "total": str(quote.total),
            },
            "dates": {
                "quote_date": str(quote.quote_date) if quote.quote_date else None,
                "expiry_date": str(quote.expiry_date) if quote.expiry_date else None,
                "sent_at": str(quote.sent_at) if quote.sent_at else None,
                "approved_at": str(quote.approved_at) if quote.approved_at else None,
                "rejected_at": str(quote.rejected_at) if quote.rejected_at else None,
                "converted_at": str(quote.converted_at) if quote.converted_at else None,
            },
            "version": quote.version,
            "parent_quote": {
                "id": quote.parent_quote.id,
                "code": quote.parent_quote.code,
            } if quote.parent_quote else None,
        }

        if not client_view:
            # Internal-only fields: notes, prepared_by, margin
            result["notes"] = quote.notes
            result["prepared_by"] = {
                "id": quote.prepared_by.id,
                "name": quote.prepared_by.name,
            } if quote.prepared_by else None
            result["financials"]["shipping_cost"] = str(quote.shipping_cost)
            total_cost = sum(li.assembled_cost * li.quantity for li in quote.line_items.all())
            total_cost += quote.shipping_cost
            margin = quote.total - total_cost
            margin_percent = margin / total_cost * 100 if total_cost > 0 else 0
            result["margin"] = {
                "amount": str(as_money(margin)),
                "percent": str(margin_percent.quantize(__import__('decimal').Decimal("0.01"))),
            }

        # Populate session focus so any agent invoked next knows which quote
        # (and optionally which client/project) is being discussed.
        ctx_update: Dict[str, Any] = {
            "quote": {"id": quote.id, "code": quote.code, "status": quote.status},
        }
        if quote.client:
            ctx_update["client"] = {"id": quote.client.id, "name": quote.client.name}
        if quote.project:
            ctx_update["project"] = {"id": quote.project.id, "name": quote.project.name}
        result["_context_update"] = ctx_update

        return result


# =============================================================================
# QUOTE CREATE TOOLS
# =============================================================================


class QuoteLineItemInput(BaseModel):
    """A single line item to include when creating a quote."""
    description: str = Field(description="Line item description")
    category: str = Field(default="shirts", description="Product category (shirts, hoodies, hats, etc.)")
    quantity: int = Field(default=1, description="Quantity to quote")
    sku: str = Field(default="", description="Product SKU (optional)")
    color: str = Field(default="", description="Product color (optional)")
    size: str = Field(default="", description="Product size (optional)")
    blank_cost: Optional[float] = Field(default=None, description="Blank garment cost per unit")
    print_cost: Optional[float] = Field(default=None, description="Print/screen cost per unit")
    tagging_cost: Optional[float] = Field(default=None, description="Tagging cost per unit")
    decoration_cost: Optional[float] = Field(default=None, description="Decoration cost per unit (embroidery, DTG)")
    item_cost: Optional[float] = Field(default=None, description="Total item cost per unit (for giveaways)")
    range_price: Optional[float] = Field(default=None, description="Manual price selection for price_range type")
    product_id: Optional[int] = Field(default=None, description="Inventory product ID to link (use search_inventory_products to find it)")
    vendor_id: Optional[int] = Field(default=None, description="Vendor ID supplying this item")
    vendor_name: Optional[str] = Field(default=None, description="Vendor name (e.g. 'Sanmar', 'Alpha Broder') — used to resolve vendor if vendor_id not known")


class QuoteServiceLineInput(BaseModel):
    """A single service line to include when creating a quote."""
    description: str = Field(description="Service description")
    quantity: int = Field(default=1, description="Service quantity")
    vendor_rate: float = Field(description="What the vendor charges")
    markup_method: str = Field(default="percent_margin", description="Markup method: fixed_margin, percent_margin, fixed_price")
    markup_value: float = Field(default=0.40, description="Markup value (flat $ or decimal %)")


class CreateQuoteInput(BaseModel):
    """Input schema for CreateQuoteTool."""
    client_id: Optional[int] = Field(
        default=None,
        description="ID of the client (REQUIRED if client_name/client_email not provided)"
    )
    client_name: Optional[str] = Field(
        default=None,
        description="Client name — REQUIRED with client_email when client_id is unknown"
    )
    client_email: Optional[str] = Field(
        default=None,
        description="Client email — REQUIRED with client_name when client_id is unknown"
    )
    project_id: Optional[int] = Field(
        default=None,
        description="ID of the project (optional)"
    )
    project_name: Optional[str] = Field(
        default=None,
        description="Project name (helps find existing project)"
    )
    title: str = Field(
        default="",
        description="Quote title"
    )
    notes: str = Field(
        default="",
        description="Internal notes (not shown to client)"
    )
    client_message: str = Field(
        default="",
        description="Message shown to client"
    )
    tax_rate: float = Field(
        default=0.0,
        description="Tax rate (e.g., 0.08 for 8%)"
    )
    shipping_cost: float = Field(
        default=0.0,
        description="Actual shipping cost (markup will be added automatically)"
    )
    line_items: Optional[List[QuoteLineItemInput]] = Field(
        default=None,
        description="Line items to add to the quote. Include all products here."
    )
    service_lines: Optional[List[QuoteServiceLineInput]] = Field(
        default=None,
        description="Service lines to add (screen printing, tagging, etc.)"
    )


class CreateQuoteTool(BaseTool):
    """
    Create a new quote in DRAFT status.
    Quote will be created in draft status for review before sending to client.
    """
    name: str = "create_quote"
    description: str = """
    Create a new Quote in DRAFT status for review.
    A quote requires a client — the tool will find or create the client.

    Client resolution (in order):
    1. client_id → direct lookup
    2. client_email → exact match
    3. client_name → fuzzy search (single match)
    4. client_name + client_email → creates new client

    Line items are priced automatically based on pricing rules for each category.

    Returns: The created quote details including quote ID and line items.
    """
    args_schema: Type[BaseModel] = CreateQuoteInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        """Synchronous execution"""
        return self._create_quote_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        """Async execution"""
        return await sync_to_async(self._create_quote_sync)(**kwargs)

    def _resolve_client(
        self,
        client_id: Optional[int],
        client_name: Optional[str],
        client_email: Optional[str],
    ) -> tuple:
        """Find or create client. Returns (client, was_created, error_dict)."""
        if client_id:
            try:
                return User.objects.get(id=client_id, role=UserRoleChoices.CLIENT), False, None
            except User.DoesNotExist:
                pass

        if client_email:
            try:
                return User.objects.get(email__iexact=client_email, role=UserRoleChoices.CLIENT), False, None
            except User.DoesNotExist:
                pass

        if client_name:
            matches = User.objects.filter(
                name__icontains=client_name,
                role=UserRoleChoices.CLIENT
            )
            if matches.count() == 1:
                return matches.first(), False, None
            elif matches.count() > 0:
                return None, False, {"error": "Multiple clients found", "matches": [{"id": c.id, "name": c.name} for c in matches]}

        if client_name and client_email:
            return self._create_client(client_name, client_email)

        return None, False, {"error": "Client not found. Provide client_id, or client_name + client_email."}

    def _create_client(self, name: str, email: str) -> tuple:
        """Create a new client user."""
        from django.contrib.auth.hashers import make_password
        import uuid

        code = f"CL-{uuid.uuid4().hex[:6].upper()}"
        temp_password = make_password(uuid.uuid4().hex[:12])

        client = User.objects.create(
            name=name,
            email=email,
            username=email,
            password=temp_password,
            role=UserRoleChoices.CLIENT,
            code=code,
            is_active=True,
        )
        return client, True, None

    def _resolve_project(self, project_id: Optional[int], project_name: str, client) -> tuple:
        """Find or create project."""
        from project.models import Project

        if project_id:
            try:
                return Project.objects.get(id=project_id), False, None
            except Project.DoesNotExist:
                pass

        if project_name and client:
            matches = Project.objects.filter(name__icontains=project_name, client=client)
            if matches.count() == 1:
                return matches.first(), False, None
            elif matches.count() > 0:
                return matches.first(), False, None

        if project_name and client:
            project = Project.objects.create(
                name=project_name,
                client=client,
                status="active",
            )
            return project, True, None

        return None, False, None

    def _create_quote_sync(self, **kwargs) -> Dict[str, Any]:
        """Create a new quote."""
        denied = client_must()
        if denied:
            return {"error": denied}

        from decimal import Decimal
        from quoting.models import Quote, QuoteLineItem, QuoteServiceLine
        from django.utils import timezone

        # Extract params
        client_id = kwargs.get("client_id")
        client_name = kwargs.get("client_name")
        client_email = kwargs.get("client_email")
        project_id = kwargs.get("project_id")
        project_name = kwargs.get("project_name", "")
        title = kwargs.get("title", "")
        notes = kwargs.get("notes", "")
        client_message = kwargs.get("client_message", "")
        tax_rate = Decimal(str(kwargs.get("tax_rate", 0)))
        shipping_cost = Decimal(str(kwargs.get("shipping_cost", 0)))
        line_items_data = kwargs.get("line_items") or []
        service_lines_data = kwargs.get("service_lines") or []

        # Resolve client
        client, was_created, error = self._resolve_client(client_id, client_name, client_email)
        if error:
            return error
        if was_created:
            kwargs["_note"] = f"New client created: {client.name} ({client.email})"

        # Resolve project
        project = None
        if project_id or project_name:
            project, _, _ = self._resolve_project(project_id, project_name, client)

        # Get acting user
        acting_user = get_acting_user()

        # Calculate shipping with markup — quantize to 2dp to pass model validation
        shipping_markup = as_money(shipping_cost * Decimal("1.15") + Decimal("2.00"))

        # Create quote
        quote = Quote.objects.create(
            client=client,
            project=project,
            prepared_by=acting_user,
            title=title,
            notes=notes,
            client_message=client_message,
            tax_rate=tax_rate,
            shipping_cost=shipping_cost,
            shipping_estimate=shipping_markup,
            status=QuoteStatusChoices.DRAFT,
        )

        # Create line items
        created_items = []
        for item_data in line_items_data:
            category = item_data.get("category", "shirts")

            # Get pricing rule for category
            pricing_rule = PricingRule.objects.filter(category=category, is_active=True).first()

            # Resolve product and vendor FKs if provided
            linked_product = None
            if item_data.get("product_id"):
                try:
                    from inventory.models import Product as InventoryProduct
                    linked_product = InventoryProduct.objects.filter(id=item_data["product_id"]).first()
                except Exception:
                    pass

            linked_vendor = None
            if item_data.get("vendor_id"):
                try:
                    from purchase_order.models import Vendor
                    linked_vendor = Vendor.objects.filter(id=item_data["vendor_id"]).first()
                except Exception:
                    pass
            elif item_data.get("vendor_name"):
                try:
                    from purchase_order.models import Vendor
                    linked_vendor = Vendor.objects.filter(name__icontains=item_data["vendor_name"]).first()
                except Exception:
                    pass

            line_item = QuoteLineItem.objects.create(
                quote=quote,
                description=item_data.get("description", ""),
                category=category,
                quantity=item_data.get("quantity", 1),
                sku=item_data.get("sku", ""),
                color=item_data.get("color", ""),
                size=item_data.get("size", ""),
                product=linked_product,
                vendor=linked_vendor,
                blank_cost=Decimal(str(item_data.get("blank_cost") or 0)) if item_data.get("blank_cost") else None,
                print_cost=Decimal(str(item_data.get("print_cost") or 0)) if item_data.get("print_cost") else None,
                tagging_cost=Decimal(str(item_data.get("tagging_cost") or 0)) if item_data.get("tagging_cost") else None,
                decoration_cost=Decimal(str(item_data.get("decoration_cost") or 0)) if item_data.get("decoration_cost") else None,
                item_cost=Decimal(str(item_data.get("item_cost") or 0)) if item_data.get("item_cost") else None,
                range_price=Decimal(str(item_data.get("range_price"))) if item_data.get("range_price") else None,
                pricing_rule=pricing_rule,
            )
            created_items.append({
                "id": line_item.id,
                "description": line_item.description,
                "quantity": line_item.quantity,
                "client_unit_price": str(line_item.client_unit_price),
                "line_total": str(line_item.line_total),
            })

        # Create service lines
        created_services = []
        for svc_data in service_lines_data:
            service_line = QuoteServiceLine.objects.create(
                quote=quote,
                description=svc_data.get("description", ""),
                quantity=svc_data.get("quantity", 1),
                vendor_rate=Decimal(str(svc_data.get("vendor_rate", 0))),
                markup_method=svc_data.get("markup_method", "percent_margin"),
                markup_value=Decimal(str(svc_data.get("markup_value", 0.40))),
            )
            created_services.append({
                "id": service_line.id,
                "description": service_line.description,
                "quantity": service_line.quantity,
                "client_rate": str(service_line.client_rate),
                "line_total": str(service_line.line_total),
            })

        # Recalculate totals
        quote.recalculate_totals()
        quote.refresh_from_db()

        return {
            "id": quote.id,
            "code": quote.code,
            "status": quote.status,
            "client": {
                "id": client.id,
                "name": client.name,
                "email": client.email,
            } if client else None,
            "project": {
                "id": project.id,
                "name": project.name,
            } if project else None,
            "title": quote.title,
            "financials": {
                "subtotal": str(quote.subtotal),
                "shipping_estimate": str(quote.shipping_estimate),
                "tax_amount": str(quote.tax_amount),
                "total": str(quote.total),
            },
            "line_items": created_items,
            "service_lines": created_services,
            "message": "Quote created in DRAFT status. Review and send to client when ready.",
        }


# =============================================================================
# QUOTE UPDATE TOOLS
# =============================================================================


class UpdateQuoteInput(BaseModel):
    """Input schema for UpdateQuoteTool."""

    quote_id: int = Field(description="ID of the quote to update")
    title: Optional[str] = Field(default=None, description="New title")
    notes: Optional[str] = Field(default=None, description="Internal notes")
    client_message: Optional[str] = Field(default=None, description="Message for client")
    tax_rate: Optional[float] = Field(default=None, description="New tax rate")
    shipping_cost: Optional[float] = Field(default=None, description="New actual shipping cost")


class UpdateQuoteTool(BaseTool):
    """
    Update an existing quote (DRAFT or REVISION_REQUESTED status only).
    Can update title, notes, client_message, tax_rate, shipping_cost.
    """
    name: str = "update_quote"
    description: str = """
    Update an existing quote. Only quotes in DRAFT or REVISION_REQUESTED status can be updated.
    Can update: title, notes, client_message, tax_rate, shipping_cost.
    """
    args_schema: Type[BaseModel] = UpdateQuoteInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._update_quote_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._update_quote_sync)(**kwargs)

    def _update_quote_sync(self, **kwargs) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        from decimal import Decimal

        quote_id = kwargs.get("quote_id")
        title = kwargs.get("title")
        notes = kwargs.get("notes")
        client_message = kwargs.get("client_message")
        tax_rate = kwargs.get("tax_rate")
        shipping_cost = kwargs.get("shipping_cost")

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        if quote.status not in [QuoteStatusChoices.DRAFT, QuoteStatusChoices.REVISION_REQUESTED]:
            return {"error": f"Cannot update quote in '{quote.status}' status. Only DRAFT or REVISION_REQUESTED quotes can be updated."}

        # Update fields
        if title is not None:
            quote.title = title
        if notes is not None:
            quote.notes = notes
        if client_message is not None:
            quote.client_message = client_message
        if tax_rate is not None:
            quote.tax_rate = Decimal(str(tax_rate))
        if shipping_cost is not None:
            quote.shipping_cost = Decimal(str(shipping_cost))
            # Recalculate shipping with markup
            quote.shipping_estimate = quote.shipping_cost * Decimal("1.15") + Decimal("2.00")

        quote.save()
        quote.recalculate_totals()
        quote.refresh_from_db()

        return {
            "id": quote.id,
            "code": quote.code,
            "status": quote.status,
            "title": quote.title,
            "financials": {
                "subtotal": str(quote.subtotal),
                "shipping_estimate": str(quote.shipping_estimate),
                "tax_amount": str(quote.tax_amount),
                "total": str(quote.total),
            },
            "message": "Quote updated successfully.",
        }


class AddQuoteLineItemInput(BaseModel):
    """Input schema for AddQuoteLineItemTool."""

    quote_id: int = Field(description="ID of the quote to add line item to")
    description: str = Field(description="Line item description")
    category: str = Field(default="shirts", description="Product category")
    quantity: int = Field(default=1, description="Quantity")
    sku: str = Field(default="", description="Product SKU (optional)")
    color: str = Field(default="", description="Product color (optional)")
    size: str = Field(default="", description="Product size (optional)")
    blank_cost: Optional[float] = Field(default=None, description="Blank garment cost per unit")
    print_cost: Optional[float] = Field(default=None, description="Print/screen cost per unit")
    tagging_cost: Optional[float] = Field(default=None, description="Tagging cost per unit")
    decoration_cost: Optional[float] = Field(default=None, description="Decoration cost per unit")
    item_cost: Optional[float] = Field(default=None, description="Total item cost per unit")
    range_price: Optional[float] = Field(default=None, description="Manual price for price_range type")


class AddQuoteLineItemTool(BaseTool):
    """
    Add a line item to an existing quote (DRAFT or REVISION_REQUESTED status only).
    Line item is priced automatically based on category pricing rules.
    """
    name: str = "add_quote_line_item"
    description: str = """
    Add a new line item to an existing quote.
    Only quotes in DRAFT or REVISION_REQUESTED status can be modified.
    Line item pricing is calculated automatically based on category rules.
    """
    args_schema: Type[BaseModel] = AddQuoteLineItemInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._add_line_item_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._add_line_item_sync)(**kwargs)

    def _add_line_item_sync(self, **kwargs) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        from decimal import Decimal

        quote_id = kwargs.get("quote_id")
        category = kwargs.get("category", "shirts")

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        if quote.status not in [QuoteStatusChoices.DRAFT, QuoteStatusChoices.REVISION_REQUESTED]:
            return {"error": f"Cannot add line item to quote in '{quote.status}' status."}

        # Get pricing rule
        pricing_rule = PricingRule.objects.filter(category=category, is_active=True).first()

        line_item = QuoteLineItem.objects.create(
            quote=quote,
            description=kwargs.get("description", ""),
            category=category,
            quantity=kwargs.get("quantity", 1),
            sku=kwargs.get("sku", ""),
            color=kwargs.get("color", ""),
            size=kwargs.get("size", ""),
            blank_cost=Decimal(str(kwargs["blank_cost"])) if kwargs.get("blank_cost") else None,
            print_cost=Decimal(str(kwargs["print_cost"])) if kwargs.get("print_cost") else None,
            tagging_cost=Decimal(str(kwargs["tagging_cost"])) if kwargs.get("tagging_cost") else None,
            decoration_cost=Decimal(str(kwargs["decoration_cost"])) if kwargs.get("decoration_cost") else None,
            item_cost=Decimal(str(kwargs["item_cost"])) if kwargs.get("item_cost") else None,
            range_price=Decimal(str(kwargs["range_price"])) if kwargs.get("range_price") else None,
            pricing_rule=pricing_rule,
        )

        quote.recalculate_totals()

        return {
            "id": line_item.id,
            "description": line_item.description,
            "category": line_item.category,
            "quantity": line_item.quantity,
            "client_unit_price": str(line_item.client_unit_price),
            "line_total": str(line_item.line_total),
            "quote_total": str(quote.total),
            "message": "Line item added to quote.",
        }


# =============================================================================
# QUOTE LIFECYCLE TOOLS
# =============================================================================


class SendQuoteToClientInput(BaseModel):
    """Input schema for SendQuoteToClientTool."""

    quote_id: int = Field(description="ID of the quote to send")


class SendQuoteToClientTool(BaseTool):
    """
    Send a quote to the client (DRAFT or PENDING_REVIEW status).
    Transitions quote to SENT status.
    """
    name: str = "send_quote_to_client"
    description: str = """
    Send a quote to the client.
    Only quotes in DRAFT or PENDING_REVIEW status can be sent.
    Transitions quote to SENT status.
    """
    args_schema: Type[BaseModel] = SendQuoteToClientInput

    def _run(self, quote_id: int) -> Dict[str, Any]:
        return self._send_quote_sync(quote_id)

    async def _arun(self, quote_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._send_quote_sync)(quote_id)

    def _send_quote_sync(self, quote_id: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        if quote.status not in [
            QuoteStatusChoices.DRAFT,
            QuoteStatusChoices.PENDING_REVIEW,
            QuoteStatusChoices.FAILED,
        ]:
            return {"error": f"Cannot send quote in '{quote.status}' status. Only DRAFT, PENDING_REVIEW, or FAILED quotes can be sent."}

        quote.status = QuoteStatusChoices.SENT
        quote.save()

        return {
            "id": quote.id,
            "code": quote.code,
            "status": quote.status,
            "message": f"Quote {quote.code} sent to client.",
        }


class ApproveQuoteInput(BaseModel):
    """Input schema for ApproveQuoteTool."""

    quote_id: int = Field(description="ID of the quote to approve")


class ApproveQuoteTool(BaseTool):
    """
    Approve a quote that was sent to client (SENT status).
    Transitions quote to APPROVED status.
    """
    name: str = "approve_quote"
    description: str = """
    Approve a quote that was sent to the client.
    Only quotes in SENT status can be approved.
    Transitions quote to APPROVED status.
    """
    args_schema: Type[BaseModel] = ApproveQuoteInput

    def _run(self, quote_id: int) -> Dict[str, Any]:
        return self._approve_quote_sync(quote_id)

    async def _arun(self, quote_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._approve_quote_sync)(quote_id)

    def _approve_quote_sync(self, quote_id: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        if quote.status != QuoteStatusChoices.SENT:
            return {"error": f"Cannot approve quote in '{quote.status}' status. Only SENT quotes can be approved."}

        quote.status = QuoteStatusChoices.APPROVED
        quote.save()

        return {
            "id": quote.id,
            "code": quote.code,
            "status": quote.status,
            "message": f"Quote {quote.code} approved.",
        }


class RejectQuoteInput(BaseModel):
    """Input schema for RejectQuoteTool."""

    quote_id: int = Field(description="ID of the quote to reject")


class RejectQuoteTool(BaseTool):
    """
    Reject a quote (any status).
    Transitions quote to REJECTED status.
    """
    name: str = "reject_quote"
    description: str = """
    Reject a quote.
    Can reject quotes in any status.
    Transitions quote to REJECTED status.
    """
    args_schema: Type[BaseModel] = RejectQuoteInput

    def _run(self, quote_id: int) -> Dict[str, Any]:
        return self._reject_quote_sync(quote_id)

    async def _arun(self, quote_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._reject_quote_sync)(quote_id)

    def _reject_quote_sync(self, quote_id: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        quote.status = QuoteStatusChoices.REJECTED
        quote.save()

        return {
            "id": quote.id,
            "code": quote.code,
            "status": quote.status,
            "message": f"Quote {quote.code} rejected.",
        }


class RequestQuoteRevisionInput(BaseModel):
    """Input schema for RequestQuoteRevisionTool."""

    quote_id: int = Field(description="ID of the quote to request revision for")


class RequestQuoteRevisionTool(BaseTool):
    """
    Request revision for a quote (SENT status).
    Transitions quote to REVISION_REQUESTED status.
    """
    name: str = "request_quote_revision"
    description: str = """
    Request a revision for a quote that was sent to client.
    Only quotes in SENT status can have revisions requested.
    Transitions quote to REVISION_REQUESTED status.
    """
    args_schema: Type[BaseModel] = RequestQuoteRevisionInput

    def _run(self, quote_id: int) -> Dict[str, Any]:
        return self._request_revision_sync(quote_id)

    async def _arun(self, quote_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._request_revision_sync)(quote_id)

    def _request_revision_sync(self, quote_id: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        if quote.status != QuoteStatusChoices.SENT:
            return {"error": f"Cannot request revision for quote in '{quote.status}' status. Only SENT quotes can request revisions."}

        quote.status = QuoteStatusChoices.REVISION_REQUESTED
        quote.save()

        return {
            "id": quote.id,
            "code": quote.code,
            "status": quote.status,
            "message": f"Revision requested for quote {quote.code}.",
        }


class ConvertQuoteToOrderInput(BaseModel):
    """Input schema for ConvertQuoteToOrderTool."""

    quote_id: int = Field(description="ID of the quote to convert to order")


class ConvertQuoteToOrderTool(BaseTool):
    """
    Convert an APPROVED quote to a client order and purchase orders.
    This creates a Client Order and POs for each vendor.
    Quote must be APPROVED. If no project is assigned, one is auto-created.
    """
    name: str = "convert_quote_to_order"
    description: str = """
    Convert an APPROVED quote to a client order and purchase orders.
    Creates a Client Order and separates Purchase Orders by vendor.
    Quote must be APPROVED. If the quote has no project, a project is auto-created.
    """
    args_schema: Type[BaseModel] = ConvertQuoteToOrderInput

    def _run(self, quote_id: int) -> Dict[str, Any]:
        return self._convert_to_order_sync(quote_id)

    async def _arun(self, quote_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._convert_to_order_sync)(quote_id)

    def _convert_to_order_sync(self, quote_id: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        from quoting.services.pricing_engine import QuoteConverter
        from django.core.exceptions import ValidationError

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        if quote.status != QuoteStatusChoices.APPROVED:
            return {"error": f"Cannot convert quote in '{quote.status}' status. Only APPROVED quotes can be converted to orders."}

        try:
            result = QuoteConverter.convert_to_order(quote)
            return {
                "quote_code": result["quote"].code,
                "client_order_id": result["client_order"].pk,
                "purchase_order_ids": [po.pk for po in result["purchase_orders"]],
                "project_id": result["quote"].project_id,
                "message": f"Quote {quote.code} converted to Order #{result['client_order'].pk}.",
            }
        except (ValueError, ValidationError) as e:
            return {"error": str(e)}


class DeleteQuoteInput(BaseModel):
    """Input schema for DeleteQuoteTool."""

    quote_id: int = Field(description="ID of the quote to delete")


class DeleteQuoteTool(BaseTool):
    """
    Delete a quote (DRAFT status only).
    Only quotes in DRAFT status can be deleted.
    """
    name: str = "delete_quote"
    description: str = """
    Delete a quote.
    Only quotes in DRAFT status can be deleted.
    This action cannot be undone.
    """
    args_schema: Type[BaseModel] = DeleteQuoteInput

    def _run(self, quote_id: int) -> Dict[str, Any]:
        return self._delete_quote_sync(quote_id)

    async def _arun(self, quote_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._delete_quote_sync)(quote_id)

    def _delete_quote_sync(self, quote_id: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied}

        try:
            quote = Quote.objects.get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": "Quote not found", "quote_id": quote_id}

        if quote.status != QuoteStatusChoices.DRAFT:
            return {"error": f"Cannot delete quote in '{quote.status}' status. Only DRAFT quotes can be deleted."}

        code = quote.code
        quote.delete()

        return {
            "message": f"Quote {code} deleted successfully.",
        }