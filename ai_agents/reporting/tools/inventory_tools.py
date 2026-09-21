"""
ORM reporting tools — inventory domain.

User identity is read from the acting-user contextvar set by the orchestrator
engine before each tool call. Tools never ask the LLM for user_id or role.

Inventory model notes:
  - Product.inventory_locations  (not inventorylocation)
  - InventoryLocation.quantity   — stock level per location
"""
import logging
from typing import Any, Type

from asgiref.sync import sync_to_async
from django.db.models import Sum, F
from langchain_core.tools import BaseTool
from pydantic import BaseModel

from ai_agents.tools._scope import get_acting_user

logger = logging.getLogger(__name__)

# Roles that see ALL data unscoped (no created_by/user filter applied)
_ADMIN_ROLES = {"super_admin", "admin", "owner", "manager_project"}


def _get_user_context() -> tuple[int | None, str]:
    """Return (user_id, user_role) from the acting-user contextvar."""
    user = get_acting_user()
    if user is None:
        return None, "owner"  # unscoped fallback (e.g. pipeline direct call)
    return user.id, str(getattr(user, "role", "owner"))


class EmptyInput(BaseModel):
    pass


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
