"""
LangChain tools for sales order management.
"""
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from client.models import Order, OrderItem
from client.constants import OrderStatusChoices
from user.models import ClientUser
from project.models import Project
from integration.models import GmailEmail
from inventory.models import Product


class CreateSalesOrderInput(BaseModel):
    """Input schema for CreateSalesOrderTool."""
    client_id: int = Field(description="ID of the client placing the order")
    project_id: Optional[int] = Field(
        default=None,
        description="ID of the project this order is for (if mentioned in email)"
    )
    source_email_id: Optional[int] = Field(
        default=None,
        description="ID of the email this order was extracted from"
    )
    ai_confidence: str = Field(
        default="medium",
        description="Confidence level of extraction: high, medium, low"
    )
    extraction_summary: str = Field(
        description="Brief summary of what was extracted from email"
    )
    ambiguities: Optional[List[str]] = Field(
        default=None,
        description="List of ambiguities or uncertainties in extraction"
    )


class CreateSalesOrderTool(BaseTool):
    """
    Create a new sales order for a client.
    Order will be created in PENDING status for PM review and confirmation.
    Stock will NOT be deducted until PM confirms the order.
    """
    name: str = "create_sales_order"
    description: str = """
    Create a new sales order from email analysis.
    The order will be created with PENDING status and requires PM confirmation.
    Stock will NOT be deducted until the PM confirms the order.

    After creating the order, use add_order_item tool to add products.

    Returns: The created order details including order ID.
    """
    args_schema: Type[BaseModel] = CreateSalesOrderInput

    def _run(
        self,
        client_id: int,
        project_id: Optional[int] = None,
        source_email_id: Optional[int] = None,
        ai_confidence: str = "medium",
        extraction_summary: str = "",
        ambiguities: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Synchronous execution"""
        return self._create_order_sync(
            client_id, project_id, source_email_id,
            ai_confidence, extraction_summary, ambiguities
        )

    async def _arun(
        self,
        client_id: int,
        project_id: Optional[int] = None,
        source_email_id: Optional[int] = None,
        ai_confidence: str = "medium",
        extraction_summary: str = "",
        ambiguities: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Async execution"""
        return await sync_to_async(self._create_order_sync)(
            client_id, project_id, source_email_id,
            ai_confidence, extraction_summary, ambiguities
        )

    def _create_order_sync(
        self,
        client_id: int,
        project_id: Optional[int] = None,
        source_email_id: Optional[int] = None,
        ai_confidence: str = "medium",
        extraction_summary: str = "",
        ambiguities: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Execute order creation."""
        try:
            from notification.models import Notification
            from notification.constants import NotificationTypeChoices
            from user.models import User
            from user.constants import UserRoleChoices

            client = ClientUser.objects.get(id=client_id)

            # Validate project if provided
            project = None
            if project_id:
                try:
                    project = Project.objects.get(id=project_id)
                except Project.DoesNotExist:
                    return {'error': f'Project with ID {project_id} not found'}

            # Validate source email if provided
            source_email = None
            if source_email_id:
                try:
                    source_email = GmailEmail.objects.get(id=source_email_id)
                except GmailEmail.DoesNotExist:
                    return {'error': f'Email with ID {source_email_id} not found'}

            # Prepare AI processing notes
            ai_notes = {
                'source_email_id': source_email_id,
                'confidence': ai_confidence,
                'extraction_summary': extraction_summary,
                'ambiguities': ambiguities or [],
                'matched_products': [],  # Will be populated by add_order_item
            }

            # Create order
            order = Order.objects.create(
                client=client,
                project=project,
                source_email=source_email,
                status=OrderStatusChoices.PENDING,
                is_ai_generated=True,
                ai_processing_notes=ai_notes,
            )

            # Send notification to Project Managers
            project_managers = User.objects.filter(
                role=UserRoleChoices.PROJECT_MANAGER,
                is_active=True,
            ).order_by("id")

            if project_managers.exists():
                project_name = project.name if project else "N/A"
                confidence_emoji = {
                    'high': '✅',
                    'medium': '⚠️',
                    'low': '❓'
                }.get(ai_confidence, '❓')

                notification_title = f"AI created sales order #{order.id} - Review needed"
                notification_message = (
                    f"{confidence_emoji} Confidence: {ai_confidence.upper()}\n"
                    f"Client: {client.name}\n"
                    f"Project: {project_name}\n"
                    f"Summary: {extraction_summary}\n"
                    f"{'Ambiguities: ' + ', '.join(ambiguities) if ambiguities else ''}"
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
                'status': order.status,
                'client': client.name,
                'project': project.name if project else None,
                'created_at': str(order.created_at),
                'message': f'Sales order #{order.id} created with PENDING status for PM review',
                'notification_sent': project_managers.exists(),
            }

        except ClientUser.DoesNotExist:
            return {'error': f'Client with ID {client_id} not found'}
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
                'message': f'Added {quantity}x {product.name} to order #{order.id} (stock will be deducted after PM confirmation)'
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
