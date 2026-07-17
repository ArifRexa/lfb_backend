"""
LangChain tools for sales order management.

Provides tools for:
- Creating orders and adding items
- Searching orders by code, client, status
- Getting order details
- Updating order status
"""
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q, Count, Sum
from django.utils import timezone

from client.models import Order, OrderItem
from client.constants import OrderStatusChoices
from user.models import ClientUser, User
from user.constants import UserRoleChoices
from project.models import Project
from integration.models import GmailEmail
from inventory.models import Product
from ai_agents.tools._scope import (
    client_must,
    client_owns,
    scope_queryset_for_user,
)


class OrderItemInput(BaseModel):
    """A single line item to include when creating an order."""
    product_id: int = Field(description="ID of the product (use variant ID if specific variant)")
    quantity: int = Field(description="Quantity to order")
    color: str = Field(default="", description="Requested color (optional)")
    unit_price: Optional[float] = Field(default=None, description="Unit price (optional)")
    email_mention: Optional[str] = Field(default=None, description="How product was mentioned in source")


class CreateSalesOrderInput(BaseModel):
    """Input schema for CreateSalesOrderTool."""
    client_id: Optional[int] = Field(
        default=None,
        description="ID of the client (REQUIRED if client_name/client_email not provided)"
    )
    client_name: Optional[str] = Field(
        default=None,
        description="Client name — REQUIRED with client_email when client_id is unknown. Used to find or create."
    )
    client_email: Optional[str] = Field(
        default=None,
        description="Client email — REQUIRED with client_name when client_id is unknown. Used to find or create."
    )
    project_id: Optional[int] = Field(
        default=None,
        description="ID of the project (if known). If not provided, one will be found or created."
    )
    project_name: Optional[str] = Field(
        default=None,
        description="Project name — helps find existing project or name the new one"
    )
    source_email_id: Optional[int] = Field(
        default=None,
        description="ID of the email this order was extracted from"
    )
    source_fireflies_id: Optional[int] = Field(
        default=None,
        description="ID of the Fireflies transcript this order was extracted from"
    )
    source_slack_message_id: Optional[int] = Field(
        default=None,
        description="ID of the Slack message this order was extracted from"
    )
    ai_confidence: str = Field(
        default="medium",
        description="Confidence level of extraction: high, medium, low"
    )
    extraction_summary: str = Field(
        description="Brief summary of what was extracted"
    )
    ambiguities: Optional[List[str]] = Field(
        default=None,
        description="List of ambiguities or uncertainties in extraction"
    )
    items: Optional[List[OrderItemInput]] = Field(
        default=None,
        description="Line items to add to the order. Include ALL products here so "
                    "the order and items are created together in one step."
    )


class CreateSalesOrderTool(BaseTool):
    """
    Create a new sales order for a client.
    Order will be created in PENDING status for PM review and confirmation.
    Stock will NOT be deducted until PM confirms the order.
    """
    name: str = "create_sales_order"
    description: str = """
    Create a new Client Order (CO) in PENDING (Draft) status for PM review.
    A CO ALWAYS requires a client and a project — the tool will find or create them.

    Client resolution (in order):
    1. client_id → direct lookup
    2. client_email → exact match
    3. client_name → fuzzy search (single match)
    4. client_name + client_email → creates new client
    You MUST provide at least one of: client_id, or client_name + client_email.

    Project resolution (in order):
    1. project_id → direct lookup
    2. project_name + client → search existing, or create new
    If nothing provided, a project is auto-created named "Order from {client}".

    IMPORTANT: Include ALL line items in the `items` field so the order and its
    items are created together atomically. This is the PREFERRED approach.
    Only use add_order_item separately when adding items to an EXISTING order later.

    Returns: The created order details including order ID and items created.
    """
    args_schema: Type[BaseModel] = CreateSalesOrderInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        """Synchronous execution"""
        return self._create_order_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        """Async execution"""
        return await sync_to_async(self._create_order_sync)(**kwargs)

    def _resolve_client(
        self,
        client_id: Optional[int],
        client_name: Optional[str],
        client_email: Optional[str],
    ) -> tuple:
        """
        Find or create client. Returns (client, was_created, error_dict).
        Priority: client_id → email lookup → name search → create new.
        """
        from django.contrib.auth.hashers import make_password
        import uuid

        # 1. Direct ID lookup
        if client_id:
            try:
                return ClientUser.objects.get(id=client_id), False, None
            except ClientUser.DoesNotExist:
                pass  # Fall through to name/email lookup

        # 2. Email lookup (exact)
        if client_email:
            client = User.objects.filter(
                email__iexact=client_email,
                role=UserRoleChoices.CLIENT,
            ).first()
            if client:
                return client, False, None

        # 3. Name search (fuzzy)
        if client_name:
            matches = User.objects.filter(
                name__icontains=client_name,
                role=UserRoleChoices.CLIENT,
            )
            if matches.count() == 1:
                return matches.first(), False, None

        # 4. Create new client if we have enough info
        if client_name and client_email:
            username = client_email.split("@")[0] + "_" + str(uuid.uuid4())[:8]
            client = User.objects.create(
                username=username,
                name=client_name,
                email=client_email,
                password=make_password(uuid.uuid4().hex),
                role=UserRoleChoices.CLIENT,
            )
            return client, True, None

        # Not enough info
        return None, False, {
            'error': 'Client not found. Provide client_id, or both client_name and client_email to create one.'
        }

    def _resolve_project(
        self,
        project_id: Optional[int],
        project_name: Optional[str],
        client,
    ) -> tuple:
        """
        Find an EXISTING project. Returns (project, was_created, error_dict).

        This tool never auto-creates a hollow project. If no matching project
        exists, it returns an error telling the caller (the order_management
        agent) to route to `project_creation` first and retry with the new
        project_id. This prevents CO records with incomplete Project rows
        (no work_type, brief, delivery method, etc.).
        """
        # 1. Direct ID lookup
        if project_id:
            try:
                return Project.objects.get(id=project_id), False, None
            except Project.DoesNotExist:
                return (
                    None,
                    False,
                    {
                        "success": False,
                        "error": f"Project with id={project_id} not found.",
                        "needs_project_creation": True,
                    },
                )

        # 2. Search by name for this client
        if project_name and client:
            project = Project.objects.filter(
                name__icontains=project_name,
                client=client,
            ).first()
            if project:
                return project, False, None

        # 3. No project found — refuse to auto-create. Signal the agent
        #    to route to project_creation.
        return (
            None,
            False,
            {
                "success": False,
                "error": (
                    "No matching project found for this order. "
                    "Route to project_creation agent to create a proper project "
                    "first, then retry create_sales_order with the returned "
                    "project_id."
                ),
                "needs_project_creation": True,
                "client_id": client.id if client else None,
                "suggested_project_name": project_name,
            },
        )

    def _create_order_sync(
        self,
        client_id: Optional[int] = None,
        client_name: Optional[str] = None,
        client_email: Optional[str] = None,
        project_id: Optional[int] = None,
        project_name: Optional[str] = None,
        source_email_id: Optional[int] = None,
        source_fireflies_id: Optional[int] = None,
        source_slack_message_id: Optional[int] = None,
        ai_confidence: str = "medium",
        extraction_summary: str = "",
        ambiguities: Optional[List[str]] = None,
        items: Optional[List[dict]] = None,
    ) -> Dict[str, Any]:
        """Execute order creation with auto find-or-create for client and project."""
        denied = client_must()
        if denied:
            return {"success": False, "error": denied}
        try:
            from notification.models import Notification
            from notification.constants import NotificationTypeChoices
            from django.utils import timezone
            from datetime import timedelta

            # --- Resolve client ---
            client, client_created, err = self._resolve_client(
                client_id, client_name, client_email
            )
            if err:
                return err

            # --- Resolve project ---
            project, project_created, err = self._resolve_project(
                project_id, project_name, client
            )
            if err:
                return err

            # Idempotency check: prevent duplicate orders within 5 minutes
            recent_cutoff = timezone.now() - timedelta(minutes=5)
            recent_orders = Order.objects.filter(
                client=client,
                project=project,
                is_ai_generated=True,
                created_at__gte=recent_cutoff,
            )

            if recent_orders.exists():
                for order in recent_orders:
                    existing_notes = order.ai_processing_notes or {}
                    existing_summary = existing_notes.get('extraction_summary', '')
                    if (extraction_summary and
                        existing_summary and
                        len(set(extraction_summary.lower().split()) &
                            set(existing_summary.lower().split())) > 3):
                        return {
                            'error': f'Duplicate order detected: Order #{order.id} was already created '
                                    f'{int((timezone.now() - order.created_at).total_seconds() / 60)} minutes ago '
                                    f'with similar details. Please use that order instead.',
                            'existing_order_id': order.id,
                            'is_duplicate': True,
                        }

            # Resolve source objects
            source_email = None
            if source_email_id:
                source_email = GmailEmail.objects.filter(id=source_email_id).first()

            source_fireflies = None
            if source_fireflies_id:
                from integration.models import FirefliesMeeting
                source_fireflies = FirefliesMeeting.objects.filter(id=source_fireflies_id).first()

            source_slack_message = None
            if source_slack_message_id:
                from integration.models import SlackMessage
                source_slack_message = SlackMessage.objects.filter(id=source_slack_message_id).first()

            # Determine source type for notes
            source_type = "manual"
            if source_email:
                source_type = "email"
            elif source_fireflies:
                source_type = "transcript"
            elif source_slack_message:
                source_type = "slack"

            # Prepare AI processing notes
            ai_notes = {
                'source_type': source_type,
                'source_email_id': source_email_id,
                'source_fireflies_id': source_fireflies_id,
                'source_slack_message_id': source_slack_message_id,
                'confidence': ai_confidence,
                'extraction_summary': extraction_summary,
                'ambiguities': ambiguities or [],
                'matched_products': [],
                'client_created': client_created,
                'project_created': project_created,
            }

            # Create order
            order = Order.objects.create(
                client=client,
                project=project,
                source_email=source_email,
                source_fireflies=source_fireflies,
                source_slack_message=source_slack_message,
                status=OrderStatusChoices.PENDING,
                is_ai_generated=True,
                ai_processing_notes=ai_notes,
            )

            # --- Create inline items (if provided) ---
            created_items = []
            if items:
                for item_data in items:
                    if isinstance(item_data, BaseModel):
                        item_data = item_data.model_dump()
                    try:
                        product = Product.objects.select_related('parent').get(
                            id=item_data['product_id']
                        )
                        oi = OrderItem.objects.create(
                            order=order,
                            product=product,
                            quantity=item_data['quantity'],
                            color=item_data.get('color', ''),
                            unit_price=item_data.get('unit_price') or 0,
                        )
                        # Track in AI notes
                        ai_notes['matched_products'].append({
                            'email_mention': item_data.get('email_mention'),
                            'matched_to_product_id': product.id,
                            'matched_to_product_name': product.name,
                            'is_variant': product.parent is not None,
                            'parent_product_name': product.parent.name if product.parent else None,
                            'quantity': item_data['quantity'],
                            'stock_available': product.quantity,
                        })
                        created_items.append({
                            'order_item_id': oi.id,
                            'product_id': product.id,
                            'product_name': product.name,
                            'quantity': item_data['quantity'],
                        })
                    except Product.DoesNotExist:
                        created_items.append({
                            'error': f"Product ID {item_data.get('product_id')} not found",
                        })
                    except Exception as item_err:
                        created_items.append({
                            'error': f"Failed to add item: {str(item_err)}",
                        })
                # Save updated AI notes with matched products
                if ai_notes['matched_products']:
                    order.ai_processing_notes = ai_notes
                    order.save(update_fields=['ai_processing_notes'])

            # Evaluate badge rules on the new order (after items so co_no_items resolves)
            try:
                from ai_agents.services.badge_rules import BadgeRulesEngine
                BadgeRulesEngine().evaluate_object(order)
            except Exception:
                pass  # Don't block order creation if badge eval fails

            # Send notification to Project Managers
            project_managers = User.objects.filter(
                role=UserRoleChoices.PROJECT_MANAGER,
                is_active=True,
            ).order_by("id")

            if project_managers.exists():
                confidence_emoji = {
                    'high': '\u2705',
                    'medium': '\u26a0\ufe0f',
                    'low': '\u2753'
                }.get(ai_confidence, '\u2753')

                created_notes = []
                if client_created:
                    created_notes.append(f"New client created: {client.name}")
                if project_created:
                    created_notes.append(f"New project created: {project.name}")

                notification_title = f"AI created sales order #{order.id} - Review needed"
                notification_message = (
                    f"{confidence_emoji} Confidence: {ai_confidence.upper()}\n"
                    f"Source: {source_type}\n"
                    f"Client: {client.name}\n"
                    f"Project: {project.name}\n"
                    f"Summary: {extraction_summary}\n"
                    f"{'Ambiguities: ' + ', '.join(ambiguities) if ambiguities else ''}"
                    f"{chr(10) + chr(10).join(created_notes) if created_notes else ''}"
                )

                Notification.add_notification(
                    title=notification_title,
                    message=notification_message,
                    notification_type=NotificationTypeChoices.AI_SALES_ORDER_CREATED,
                    content_object=order,
                    recipients=project_managers,
                )

            return {
                'success': True,
                'order_id': order.id,
                'order_code': order.code,
                'status': order.status,
                'source_type': source_type,
                'client': client.name,
                'client_id': client.id,
                'client_created': client_created,
                'project': project.name,
                'project_id': project.id,
                'project_created': project_created,
                'created_at': str(order.created_at),
                'items_created': created_items,
                'items_count': len([i for i in created_items if 'order_item_id' in i]),
                'message': f'Sales order #{order.id} created with PENDING status for PM review'
                           + (f' with {len(created_items)} item(s)' if created_items else ''),
                'notification_sent': project_managers.exists(),
                '_context_update': {
                    'order': {
                        'id': order.id,
                        'client_id': client.id,
                        'project_id': project.id,
                    },
                    'client': {
                        'id': client.id,
                        'name': client.name,
                    },
                    'project': {
                        'id': project.id,
                        'name': project.name,
                        'code': project.code,
                        'client_id': project.client_id,
                    },
                },
            }

        except Exception as e:
            return {'error': f'Failed to create order: {str(e)}'}


class AddOrderItemInput(BaseModel):
    """Input schema for AddOrderItemTool."""
    order_id: int = Field(description="ID of the order to add item to")
    product_id: int = Field(
        description="ID of the product to add (use variant ID if product has variants and specific variant was mentioned)"
    )
    quantity: int = Field(description="Quantity of the product")
    email_mention: Optional[str] = Field(
        default=None,
        description="How the product was mentioned in the email (for tracking)"
    )


class AddOrderItemTool(BaseTool):
    """
    Add a product to an existing sales order.
    IMPORTANT: If the email mentions specific product attributes (size, color, etc.),
    use the variant product ID. If no specific variant mentioned, use parent product ID.
    Stock will NOT be deducted until PM confirms the order.
    """
    name: str = "add_order_item"
    description: str = """
    Add a product item to a sales order.
    Use this after creating an order with create_sales_order.

    IMPORTANT - Product Variants:
    - If the email mentions "100 T-shirts Large", search for "T-shirt Large" and use the variant product ID
    - If the email mentions "100 T-shirts" without size, you can use the parent product ID
    - Always prefer specific variants when attributes are mentioned

    You should call this tool once for each distinct product mentioned in the email.
    Stock will NOT be deducted until the PM confirms the order.

    Returns: Order item details with stock availability warning if needed.
    """
    args_schema: Type[BaseModel] = AddOrderItemInput

    def _run(
        self,
        order_id: int,
        product_id: int,
        quantity: int,
        email_mention: Optional[str] = None
    ) -> Dict[str, Any]:
        """Synchronous execution"""
        return self._add_item_sync(order_id, product_id, quantity, email_mention)

    async def _arun(
        self,
        order_id: int,
        product_id: int,
        quantity: int,
        email_mention: Optional[str] = None
    ) -> Dict[str, Any]:
        """Async execution"""
        return await sync_to_async(self._add_item_sync)(
            order_id, product_id, quantity, email_mention
        )

    def _add_item_sync(
        self,
        order_id: int,
        product_id: int,
        quantity: int,
        email_mention: Optional[str] = None
    ) -> Dict[str, Any]:
        """Execute item addition."""
        denied = client_must()
        if denied:
            return {"success": False, "error": denied}
        try:
            order = Order.objects.get(id=order_id)
            product = Product.objects.select_related('parent').get(id=product_id)

            # Validate product belongs to same client
            if product.client_id != order.client_id:
                return {
                    'error': f'Product {product.name} does not belong to client {order.client.name}'
                }

            # Check stock availability (warning only, don't block)
            warning = None
            if product.quantity < quantity:
                warning = f'WARNING: Requested {quantity} but only {product.quantity} in stock for {product.name}'

            # Create order item (stock will NOT be deducted until PM confirms)
            order_item = OrderItem.objects.create(
                order=order,
                product=product,
                quantity=quantity
            )

            # Update AI processing notes with match info
            ai_notes = order.ai_processing_notes or {}
            matched_products = ai_notes.get('matched_products', [])
            matched_products.append({
                'email_mention': email_mention,
                'matched_to_product_id': product.id,
                'matched_to_product_name': product.name,
                'is_variant': product.parent is not None,
                'parent_product_name': product.parent.name if product.parent else None,
                'quantity': quantity,
                'stock_available': product.quantity,
            })
            ai_notes['matched_products'] = matched_products
            order.ai_processing_notes = ai_notes
            order.save(update_fields=['ai_processing_notes'])

            result = {
                'success': True,
                'order_item_id': order_item.id,
                'order_id': order.id,
                'product': {
                    'id': product.id,
                    'name': product.name,
                    'sku': product.sku,
                    'is_variant': product.parent is not None,
                    'parent_product': product.parent.name if product.parent else None,
                },
                'quantity': quantity,
                'stock_available': product.quantity,
                'message': f'Added {quantity}x {product.name} to order #{order.id} (stock will be deducted after PM confirmation)',
                '_context_update': {
                    'order': {
                        'id': order.id,
                        'client_id': order.client_id,
                        'project_id': order.project_id,
                    },
                },
            }

            if warning:
                result['warning'] = warning

            return result

        except Order.DoesNotExist:
            return {'error': f'Order with ID {order_id} not found'}
        except Product.DoesNotExist:
            return {'error': f'Product with ID {product_id} not found'}
        except Exception as e:
            return {'error': f'Failed to add item: {str(e)}'}


# =============================================================================
# ORDER SEARCH & QUERY TOOLS
# =============================================================================


class SearchOrdersInput(BaseModel):
    """Input schema for SearchOrdersTool."""

    query: str = Field(
        default="",
        description="Search query — CO code (e.g. CO-020), client name, client email, or project name"
    )
    client_id: Optional[int] = Field(
        default=None,
        description="Filter by client ID directly (use after get_client_details to get client_id)"
    )
    status_filter: Optional[str] = Field(
        default=None,
        description=(
            "Filter by status: pending, confirmed, in_progress, in_delivery, "
            "incomplete, po_received, delivered, billed, paid, cancelled, returned. "
            "Alias: 'open' = all non-terminal statuses (not delivered/billed/paid/"
            "cancelled/returned)."
        ),
    )
    limit: int = Field(default=10, description="Maximum results (default 10)")


# Terminal / closed order statuses — "open" excludes these.
_ORDER_CLOSED_STATUSES = frozenset(
    {
        "delivered",
        "billed",
        "paid",
        "cancelled",
        "returned",
    }
)
_ORDER_OPEN_STATUSES = frozenset(
    {
        "pending",
        "confirmed",
        "in_progress",
        "in_delivery",
        "incomplete",
        "po_received",
    }
)


class SearchOrdersTool(BaseTool):
    """
    Search for orders by CO code, client name, client email, or project name.
    Also supports filtering by client_id directly.
    """

    name: str = "search_orders"
    description: str = """
    Search customer orders by CO code (e.g. CO-020), client name, client email, or project name.
    Pass client_id to get all orders for a specific client (use get_client_details first to resolve client_id).
    For "open orders" use status_filter='open' (maps to pending/confirmed/in_progress/
    in_delivery/incomplete/po_received — there is no literal 'open' status in the DB).
    Returns a list of matching orders with status, client, project, and item count.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchOrdersInput

    def _run(
        self, query: str = "", client_id: Optional[int] = None, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return self._search_orders_sync(query, client_id, status_filter, min(limit, 20))

    async def _arun(
        self, query: str = "", client_id: Optional[int] = None, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return await sync_to_async(self._search_orders_sync)(
            query, client_id, status_filter, min(limit, 20)
        )

    def _search_orders_sync(
        self, query: str = "", client_id: Optional[int] = None, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        """Execute order search."""
        import re as _re
        queryset = Order.objects.select_related("client", "project")
        queryset = scope_queryset_for_user(queryset, client_path="client")

        # Filter by client_id first if provided
        if client_id:
            queryset = queryset.filter(client_id=client_id)

        # Apply text search if query provided
        if query and query.strip():
            q = query.strip()
            search_q = (
                Q(client__name__icontains=q)
                | Q(client__email__icontains=q)
                | Q(project__name__icontains=q)
            )
            if q.isdigit():
                search_q |= Q(id=int(q))
            else:
                co_match = _re.match(r"^CO-?(\d+)$", q, _re.IGNORECASE)
                if co_match:
                    search_q |= Q(id=int(co_match.group(1)))
            queryset = queryset.filter(search_q)

        if status_filter:
            normalized = status_filter.strip().lower()
            if normalized == "open":
                queryset = queryset.filter(status__in=_ORDER_OPEN_STATUSES)
            else:
                queryset = queryset.filter(status=normalized)

        total = queryset.count()

        orders = []
        for order in queryset.order_by("-created_at")[:limit]:
            orders.append({
                "id": order.id,
                "code": order.code,
                "status": order.status,
                "client": order.client.name if order.client else None,
                "project": order.project.name[:30] if order.project else None,
                "item_count": order.items.count(),
                "created_at": str(order.created_at.date()),
            })

        if not orders:
            hint = f"client_id={client_id}" if client_id else f"query='{query}'"
            return {"message": f"No orders found for {hint}.", "count": 0}

        result = {
            "query": query,
            "total_matches": total,
            "showing": len(orders),
            "orders": orders,
        }

        # Auto-set focus when exactly one match
        if total == 1:
            o_obj = queryset.first()
            if o_obj:
                ctx = {
                    "order": {
                        "id": o_obj.id, "code": o_obj.code, "status": o_obj.status,
                        "client_id": o_obj.client_id, "project_id": o_obj.project_id,
                    },
                }
                if o_obj.client:
                    ctx["client"] = {"id": o_obj.client.id, "name": o_obj.client.name}
                if o_obj.project:
                    ctx["project"] = {
                        "id": o_obj.project.id, "name": o_obj.project.name,
                        "code": o_obj.project.code,
                    }
                result["_context_update"] = ctx

        return result


class GetOrderDetailsInput(BaseModel):
    """Input schema for GetOrderDetailsTool."""

    order_identifier: str = Field(
        description="Order ID or order code to look up"
    )


class GetOrderDetailsTool(BaseTool):
    """
    Get detailed information about a specific order including all items.
    Use this when user asks about a specific order.
    """

    name: str = "get_order_details"
    description: str = """
    Get full details of a specific order by ID or code.
    Returns: Order info, all items, shipping info, and status history.
    """
    args_schema: Type[BaseModel] = GetOrderDetailsInput

    def _run(self, order_identifier: str) -> Dict[str, Any]:
        return self._get_order_sync(order_identifier)

    async def _arun(self, order_identifier: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_order_sync)(order_identifier)

    def _get_order_sync(self, order_identifier: str) -> Dict[str, Any]:
        """Execute order lookup."""
        import re
        order = None
        identifier = order_identifier.strip()

        if identifier.isdigit():
            # Pure number — try as DB id
            order = Order.objects.filter(
                id=int(identifier)
            ).select_related("client", "project", "ship_to_address").first()
        else:
            # Try CO-XXX format (generated code field)
            co_match = re.match(r"^CO-?(\d+)$", identifier, re.IGNORECASE)
            if co_match:
                numeric_id = int(co_match.group(1))
                order = Order.objects.filter(
                    id=numeric_id
                ).select_related("client", "project", "ship_to_address").first()

        if not order:
            return {"error": f"Order not found with identifier: {order_identifier}"}
        if client_owns(order, client_path="client"):
            return {"error": f"Order not found with identifier: {order_identifier}"}

        # Get order items
        items = []
        for item in order.items.select_related("product"):
            items.append({
                "id": item.id,
                "product_id": item.product_id,
                "product_name": item.product.name if item.product else "Unknown",
                "quantity": item.quantity,
                "delivered_quantity": item.delivered_quantity,
                "unit_price": float(item.unit_price) if item.unit_price else None,
                "color": item.color or None,
                "status": item.status,
            })

        # Get shipping address
        ship_to = None
        if order.ship_to_address:
            addr = order.ship_to_address
            ship_to = {
                "name": addr.name,
                "address_line1": addr.address_line1,
                "address_line2": addr.address_line2 or None,
                "city": addr.city,
                "state": addr.state,
                "postal_code": addr.postal_code,
            }

        # Status timestamps
        status_history = {}
        for status_field in ["pending", "confirmed", "in_progress", "in_delivery", "delivered", "billed", "paid", "cancelled"]:
            timestamp = getattr(order, f"{status_field}_at", None)
            if timestamp:
                status_history[status_field] = str(timestamp)

        # Build focus context update
        ctx_update = {
            "order": {
                "id": order.id, "code": order.code, "status": order.status,
                "client_id": order.client_id, "project_id": order.project_id,
            },
        }
        if order.client:
            ctx_update["client"] = {"id": order.client.id, "name": order.client.name}
        if order.project:
            ctx_update["project"] = {
                "id": order.project.id, "name": order.project.name,
                "code": order.project.code, "status": order.project.status,
                "client_id": order.project.client_id,
            }

        return {
            "id": order.id,
            "code": order.code,
            "status": order.status,
            "client": {
                "id": order.client.id,
                "name": order.client.name,
            } if order.client else None,
            "project": {
                "id": order.project.id,
                "name": order.project.name,
                "code": order.project.code,
            } if order.project else None,
            "items": items,
            "item_count": len(items),
            "ship_to": ship_to,
            "is_ai_generated": order.is_ai_generated,
            "ai_notes": order.ai_processing_notes if order.is_ai_generated else None,
            "status_history": status_history,
            "created_at": str(order.created_at),
            "_context_update": ctx_update,
        }


class UpdateOrderStatusInput(BaseModel):
    """Input schema for UpdateOrderStatusTool."""

    order_id: int = Field(description="ID of the order to update")
    new_status: str = Field(
        description="New status: pending, confirmed, in_progress, in_delivery, delivered, billed, paid, cancelled"
    )
    notes: Optional[str] = Field(
        default=None,
        description="Optional notes about the status change"
    )


class UpdateOrderStatusTool(BaseTool):
    """
    Update the status of an order.
    Use this when user wants to change order status (confirm, mark delivered, etc.)
    """

    name: str = "update_order_status"
    description: str = """
    Update order status. Valid statuses:
    - pending: Initial state, awaiting confirmation
    - confirmed: Order confirmed by PM
    - in_progress: Being processed/produced
    - in_delivery: Shipped, in transit
    - delivered: Received by customer
    - billed: Invoice generated
    - paid: Payment received
    - cancelled: Order cancelled

    Returns: Updated order details.
    """
    args_schema: Type[BaseModel] = UpdateOrderStatusInput

    def _run(
        self,
        order_id: int,
        new_status: str,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._update_status_sync(order_id, new_status, notes)

    async def _arun(
        self,
        order_id: int,
        new_status: str,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._update_status_sync)(order_id, new_status, notes)

    def _update_status_sync(
        self,
        order_id: int,
        new_status: str,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute status update."""
        denied = client_must()
        if denied:
            return {"success": False, "error": denied}
        # Validate status
        valid_statuses = [s[0] for s in OrderStatusChoices.choices]
        if new_status not in valid_statuses:
            return {
                "error": f"Invalid status: {new_status}. Valid: {valid_statuses}"
            }

        try:
            order = Order.objects.select_related("client", "project").get(id=order_id)
        except Order.DoesNotExist:
            return {"error": f"Order with ID {order_id} not found"}

        old_status = order.status
        order.status = new_status
        order.save()

        return {
            "success": True,
            "order_id": order.id,
            "order_code": order.code,
            "old_status": old_status,
            "new_status": new_status,
            "client": order.client.name if order.client else None,
            "message": f"Order #{order.code} status updated: {old_status} → {new_status}",
        }


class GetOrderStatsInput(BaseModel):
    """Input schema for GetOrderStatsTool."""

    client_id: Optional[int] = Field(
        default=None, description="Optional client ID to filter stats"
    )


class GetOrderStatsTool(BaseTool):
    """
    Get order statistics and analytics.
    Use this to provide order overview and metrics.
    """

    name: str = "get_order_stats"
    description: str = """
    Get order statistics - total counts, status breakdown, recent activity.
    Can filter by client_id. Returns concise summary.
    """
    args_schema: Type[BaseModel] = GetOrderStatsInput

    def _run(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_stats_sync(client_id)

    async def _arun(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_stats_sync)(client_id)

    def _get_stats_sync(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        """Execute stats gathering."""
        from datetime import timedelta

        queryset = Order.objects.all()

        if client_id:
            queryset = queryset.filter(client_id=client_id)

        # Status counts
        status_counts = {}
        for status, label in OrderStatusChoices.choices:
            count = queryset.filter(status=status).count()
            if count > 0:
                status_counts[status] = count

        # Key metrics
        total = queryset.count()
        cutoff = timezone.now() - timedelta(days=30)

        result = {
            "total_orders": total,
            "by_status": status_counts,
            "pending_review": queryset.filter(status="pending").count(),
            "in_progress": queryset.filter(status="in_progress").count(),
            "new_last_30_days": queryset.filter(created_at__gte=cutoff).count(),
            "ai_generated": queryset.filter(is_ai_generated=True).count(),
        }

        if client_id:
            try:
                client = User.objects.get(id=client_id)
                result["client"] = {"id": client.id, "name": client.name}
            except User.DoesNotExist:
                pass

        return result


# =============================================================================
# GET TASK LINKED TO CUSTOMER ORDER
# =============================================================================


class GetCustomerOrderTaskInput(BaseModel):
    order_id: int = Field(description="ID of the customer order (CO)")


class GetCustomerOrderTaskTool(BaseTool):
    """
    Check if a customer order already has a linked task.
    Returns the task details if linked, or a clear 'no task linked' message.
    Read-only.
    """

    name: str = "get_customer_order_task"
    description: str = """
    Check if a customer order (CO) already has a linked task.
    Returns task ID, name, status, and assignee if linked, otherwise states no task exists.
    Use this BEFORE creating a task from a CO to avoid duplicates.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetCustomerOrderTaskInput

    def _run(self, order_id: int) -> Dict[str, Any]:
        return self._check_sync(order_id)

    async def _arun(self, order_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._check_sync)(order_id)

    def _check_sync(self, order_id: int) -> Dict[str, Any]:
        from client.models import Order

        try:
            order = Order.objects.select_related("task", "task__assignee", "project").get(id=order_id)
        except Order.DoesNotExist:
            return {"error": f"Customer order {order_id} not found"}

        if not order.task:
            # Also check via reverse relation in case task.customer_order is set but order.task is not
            from project.models import Task
            task_via_reverse = Task.objects.filter(customer_order_id=order_id).select_related("assignee").first()
            if task_via_reverse:
                return {
                    "has_task": True,
                    "task": {
                        "id": task_via_reverse.id,
                        "name": task_via_reverse.name,
                        "status": task_via_reverse.status,
                        "assignee": task_via_reverse.assignee.name if task_via_reverse.assignee else None,
                        "project_id": task_via_reverse.project_id,
                    },
                    "order_id": order_id,
                    "order_code": order.code,
                }
            return {
                "has_task": False,
                "order_id": order_id,
                "order_code": order.code,
                "project_id": order.project_id,
                "message": f"Customer order {order.code} has no linked task yet.",
            }

        task = order.task
        return {
            "has_task": True,
            "task": {
                "id": task.id,
                "name": task.name,
                "status": task.status,
                "assignee": task.assignee.name if task.assignee else None,
                "project_id": task.project_id,
            },
            "order_id": order_id,
            "order_code": order.code,
        }


# =============================================================================
# CREATE TASK FROM CUSTOMER ORDER
# =============================================================================


class CreateTaskFromCustomerOrderInput(BaseModel):
    order_id: int = Field(description="ID of the customer order (CO) to create a task for")
    task_name: Optional[str] = Field(
        default=None,
        description="Task name. If omitted, auto-generated from CO code and first product name.",
    )
    description: Optional[str] = Field(
        default=None,
        description="Task description in HTML (inside <p> tags). Auto-generated from CO items if omitted.",
    )
    priority: int = Field(default=3, description="Priority 1 (highest) to 5 (lowest)")
    due_at: Optional[str] = Field(
        default=None,
        description="Due date YYYY-MM-DD or YYYY-MM-DD HH:MM:SS. If omitted, uses project due date.",
    )


class CreateTaskFromCustomerOrderTool(BaseTool):
    """
    Create a task from a customer order and auto-link them.
    Checks for existing task first to avoid duplicates.
    Auto-generates task name and description from CO items.
    Requires HITL approval.
    """

    name: str = "create_task_from_customer_order"
    description: str = """
    Create a production task from a customer order (CO) and auto-link them.
    ALWAYS call get_customer_order_task first to check if a task already exists.
    Auto-generates task name (e.g. 'Production - CO-001') and description from CO items.
    The task is placed in the CO's project and linked to the CO via customer_order field.
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = CreateTaskFromCustomerOrderInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        order_id: int,
        task_name: Optional[str] = None,
        description: Optional[str] = None,
        priority: int = 3,
        due_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        from client.models import Order
        from project.models import Task
        from django.db import transaction
        from datetime import datetime

        try:
            order = Order.objects.select_related("project", "client").prefetch_related("items__product").get(id=order_id)
        except Order.DoesNotExist:
            return {"error": f"Customer order {order_id} not found"}

        if not order.project:
            return {"error": f"Customer order {order.code} has no linked project — cannot create task"}

        # Check for existing task
        existing = Task.objects.filter(customer_order_id=order_id).first()
        if not existing and order.task:
            existing = order.task
        if existing:
            return {
                "error": f"Customer order {order.code} already has a linked task: '{existing.name}' (ID {existing.id}). "
                         "Use update_task_customer_order to relink if needed.",
                "existing_task_id": existing.id,
                "existing_task_name": existing.name,
            }

        # Auto-generate name if not provided
        if not task_name:
            items = list(order.items.select_related("product").all()[:2])
            if items:
                product_names = ", ".join(i.product.name for i in items if i.product)
                task_name = f"Production - {order.code} ({product_names})"
            else:
                task_name = f"Production - {order.code}"

        # Auto-generate description from items
        if not description:
            items = list(order.items.select_related("product").all())
            if items:
                rows = "".join(
                    f"<li>{i.product.name} × {i.quantity}{' — ' + i.color if i.color else ''}</li>"
                    for i in items if i.product
                )
                description = f"<p>Customer order {order.code} items:</p><ul>{rows}</ul>"
            else:
                description = f"<p>Production task for customer order {order.code}.</p>"

        parsed_due = None
        if due_at:
            try:
                parsed_due = datetime.fromisoformat(due_at)
            except ValueError:
                return {"error": f"Invalid due_at format: {due_at}. Use YYYY-MM-DD or YYYY-MM-DD HH:MM:SS."}
        elif order.project.desired_due_date or order.project.est_end_date:
            parsed_due = order.project.desired_due_date or order.project.est_end_date

        try:
            with transaction.atomic():
                task = Task(
                    project=order.project,
                    name=task_name,
                    description=description,
                    priority=priority,
                    status="awaiting_approval",
                    customer_order=order,
                )
                if parsed_due:
                    task.due_at = parsed_due
                task.save()

            return {
                "success": True,
                "task_id": task.id,
                "task_name": task.name,
                "task_status": task.status,
                "project_id": order.project_id,
                "project_name": order.project.name,
                "order_id": order_id,
                "order_code": order.code,
                "message": f"Task '{task.name}' created and linked to {order.code}.",
                "_context_update": {
                    "task": {"id": task.id, "name": task.name},
                    "order": {"id": order.id, "code": order.code},
                },
            }
        except Exception as e:
            return {"error": f"Failed to create task: {str(e)}"}
