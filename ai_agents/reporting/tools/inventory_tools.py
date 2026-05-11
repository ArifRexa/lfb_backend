"""
ORM reporting tools — inventory domain.

User identity is read from the acting-user contextvar set by the orchestrator
engine before each tool call. Tools never ask the LLM for user_id or role.

Inventory model notes:
  - Product.inventory_locations  (not inventorylocation)
  - InventoryLocation.quantity   — stock level per location
  - StockMovement.quantity_delta — quantity changed per movement
  - StockMovement.staff          — FK to user (not user_id directly)
"""
import logging
from typing import Any, Type

from asgiref.sync import sync_to_async
from django.db.models import Sum, Count, F, Q
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import get_acting_user
from ..pipeline.period_utils import parse_period

logger = logging.getLogger(__name__)

# Roles that see ALL data unscoped (no created_by/user filter applied)
_ADMIN_ROLES = {"super_admin", "admin", "owner", "manager_project"}


def _get_user_context() -> tuple[int | None, str]:
    """Return (user_id, user_role) from the acting-user contextvar."""
    user = get_acting_user()
    if user is None:
        return None, "owner"  # unscoped fallback (e.g. pipeline direct call)
    return user.id, str(getattr(user, "role", "owner"))


# ── Input schemas — no user_id/role exposed to LLM ───────────────────────────

class PeriodInput(BaseModel):
    period: str = Field(
        default="this month",
        description="Time period to report on. Examples: 'this month', 'last quarter', 'this year', 'last 30 days'. Defaults to this month.",
    )


class EmptyInput(BaseModel):
    pass


# ── Tools ─────────────────────────────────────────────────────────────────────

class GetInventoryStatusTool(BaseTool):
    name: str = "get_inventory_status"
    description: str = (
        "Returns current stock quantity per product and location. "
        "Use for inventory level reports, low-stock alerts, and warehouse capacity planning."
    )
    args_schema: Type[BaseModel] = EmptyInput

    def _run(self) -> dict[str, Any]:
        from inventory.models import Product
        user_id, user_role = _get_user_context()
        logger.debug("[get_inventory_status] user_id=%s role=%r", user_id, user_role)

        qs = Product.objects.filter(is_active=True)
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(created_by_id=user_id)

        rows = (
            qs
            .values(
                product_name=F("name"),
                product_sku=F("sku"),
                location_name=F("inventory_locations__location__name"),
            )
            .annotate(quantity=Sum("inventory_locations__quantity"))
            .order_by("product_name")[:100]
        )
        result = list(rows)
        logger.info("[get_inventory_status] OK | rows=%d", len(result))
        return {"rows": result, "row_count": len(result)}

    async def _arun(self) -> dict[str, Any]:
        return await sync_to_async(self._run)()


class GetStockMovementsTool(BaseTool):
    name: str = "get_stock_movements"
    description: str = (
        "Returns inventory stock movements (inbound/outbound) per product in a period. "
        "Use for stock flow analysis, reorder tracking, and consumption reports."
    )
    args_schema: Type[BaseModel] = PeriodInput

    def _run(self, period: str = "this month") -> dict[str, Any]:
        from inventory.models import StockMovement
        user_id, user_role = _get_user_context()
        start, end = parse_period(period)
        logger.debug("[get_stock_movements] user_id=%s role=%r period=%s to %s", user_id, user_role, start, end)

        qs = StockMovement.objects.filter(created_at__date__range=(start, end))
        if user_role not in _ADMIN_ROLES and user_id is not None:
            qs = qs.filter(Q(created_by_id=user_id) | Q(staff_id=user_id))

        rows = (
            qs
            .values("movement_type", product_name=F("product__name"))
            .annotate(
                total_quantity=Sum("quantity_delta"),
                movement_count=Count("id"),
            )
            .order_by("product_name", "movement_type")[:100]
        )
        result = list(rows)
        logger.info("[get_stock_movements] OK | rows=%d period=%s to %s", len(result), start, end)
        return {"period": f"{start} to {end}", "rows": result}

    async def _arun(self, period: str = "this month") -> dict[str, Any]:
        return await sync_to_async(self._run)(period)
