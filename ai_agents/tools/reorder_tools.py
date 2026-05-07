"""
ReorderPastOrderTool — Phase 3 quick-path for the client portal.

Spec §5 Scenario 2: "Jamie wants 750 of the same navy tees from January.
Only quantity changes." The tool has two modes:

- **Inspect mode** (`confirm=False`, the default): return every field of
  the past project paired with a Same/Change toggle payload so Bravo can
  render chips like `[Keep same | Change ...]`. Nothing is written.

- **Commit mode** (`confirm=True`, plus `diffs`): create a new Project
  applying only the caller-supplied diffs on top of the source project.
  Client ownership is enforced — a CLIENT can only reorder from projects
  belonging to their tenant.

Size ratios option: if `diffs.total_quantity` is set AND `diffs.keep_ratios`
is True AND the source project has a `merch_items[].sizes` breakdown,
each size count is scaled proportionally.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from django.db import transaction
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.services.client_permissions import tenant_owner_for
from ai_agents.tools._scope import client_owns, get_acting_user, is_client

logger = logging.getLogger(__name__)


# The fields we expose as toggle-able on a reorder. These are the client-
# visible fields from spec §4 (Data Collection Map). Price/vendor/cost
# fields are deliberately absent — they're internal.
REORDER_FIELDS: tuple[str, ...] = (
    "name",
    "brief",
    "desired_due_date",
    "ship_to_name",
    "ship_to_address",
    "ship_to_city",
    "ship_to_state",
    "ship_to_zip",
    "priority",
    "total_quantity",  # derived — sum of merch_items sizes
)


# ---------------------------------------------------------------------------
# Inspect input / output
# ---------------------------------------------------------------------------


class ReorderInput(BaseModel):
    source_project_id: int = Field(
        description="Past project to clone. Must belong to the caller's tenant."
    )
    confirm: bool = Field(
        default=False,
        description=(
            "False (default) → inspect-only: return all fields + Same/Change "
            "toggles, nothing is written. True → actually create the new project."
        ),
    )
    diffs: Dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Only honored when confirm=True. Map of reorder-field-name → new "
            "value. Unknown keys are ignored. Pass `{}` to clone verbatim."
        ),
    )
    keep_ratios: bool = Field(
        default=True,
        description=(
            "When diffs contains `total_quantity` and the source project has "
            "sizes, scale each size proportionally to hit the new total."
        ),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _scale_sizes(sizes_str: str, old_total: int, new_total: int) -> str:
    """Given 'S:50,M:100,L:50' at old_total=200 scaling to new_total=400,
    return 'S:100,M:200,L:100'. Rounding leftover goes onto the largest size.

    Accepts the same format the existing ProjectMerchItem.sizes field uses.
    Silently returns the original string on any parse failure.
    """
    try:
        parts = [p.strip() for p in (sizes_str or "").split(",") if p.strip()]
        pairs: list[tuple[str, int]] = []
        for p in parts:
            key, _, count = p.partition(":")
            pairs.append((key.strip(), int(count.strip())))
        if not pairs or old_total <= 0 or new_total <= 0:
            return sizes_str
        scaled = [(k, int(round(v * (new_total / old_total)))) for k, v in pairs]
        diff = new_total - sum(v for _, v in scaled)
        if diff and scaled:
            # Put the leftover into the biggest bucket
            big_idx = max(range(len(scaled)), key=lambda i: scaled[i][1])
            scaled[big_idx] = (scaled[big_idx][0], scaled[big_idx][1] + diff)
        return ",".join(f"{k}:{v}" for k, v in scaled)
    except Exception as exc:  # pragma: no cover — defensive
        logger.debug("reorder: size scaling failed (%s); returning raw", exc)
        return sizes_str


def _sizes_total(sizes_str: str) -> int:
    try:
        return sum(
            int(p.split(":", 1)[1]) for p in (sizes_str or "").split(",") if ":" in p
        )
    except Exception:
        return 0


def _inspect_payload(project) -> Dict[str, Any]:
    merch = [
        {
            "merch_item_id": mi.merch_item_id,
            "brand": mi.brand,
            "sizes": mi.sizes,
            "decoration_method_id": mi.decoration_method_id,
        }
        for mi in project.merch_items.all()
    ]
    total_qty = sum(_sizes_total(m["sizes"]) for m in merch)

    return {
        "source_project_id": project.id,
        "source_project_code": project.code,
        "source_project_name": project.name,
        "fields": {
            "name": project.name,
            "brief": project.brief,
            "desired_due_date": (
                project.desired_due_date.isoformat() if project.desired_due_date else None
            ),
            "ship_to_name": project.ship_to_name,
            "ship_to_address": project.ship_to_address,
            "ship_to_city": project.ship_to_city,
            "ship_to_state": project.ship_to_state,
            "ship_to_zip": project.ship_to_zip,
            "priority": project.priority,
            "total_quantity": total_qty,
        },
        "merch_items": merch,
        "hint": (
            "Call me again with confirm=true and a diffs map to create the "
            "new project. Pass only the fields the caller wants to change."
        ),
    }


# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------


class ReorderPastOrderTool(BaseTool):
    name: str = "reorder_past_order"
    description: str = (
        "Clone a past project as a new reorder. Two modes: inspect (default) "
        "returns every field with a Same/Change toggle; commit (confirm=true) "
        "creates the new project applying any diffs the caller specified. "
        "Enforces client ownership — a CLIENT can only reorder their own "
        "past projects. Size breakdowns can be scaled proportionally by "
        "passing `diffs.total_quantity` with keep_ratios=true."
    )
    args_schema: Type[BaseModel] = ReorderInput

    def _run(
        self,
        source_project_id: int,
        confirm: bool = False,
        diffs: Optional[Dict[str, Any]] = None,
        keep_ratios: bool = True,
    ) -> Dict[str, Any]:
        from project.models import Project, ProjectMerchItem

        caller = get_acting_user()
        diffs = diffs or {}

        source = (
            Project.objects.filter(id=source_project_id)
            .prefetch_related("merch_items")
            .first()
        )
        if source is None:
            return {"error": f"Project {source_project_id} not found.", "success": False}

        # Client ownership — caller must own the source project (or be staff).
        if is_client(caller):
            denied = client_owns(source, client_path="client")
            if denied:
                return {"error": denied, "success": False}

        # Inspect mode — return toggle payload
        if not confirm:
            return {"success": True, "mode": "inspect", **_inspect_payload(source)}

        # Commit mode — apply diffs atomically
        owner = tenant_owner_for(caller) if is_client(caller) else source.client

        simple_fields = {
            "name",
            "brief",
            "desired_due_date",
            "ship_to_name",
            "ship_to_address",
            "ship_to_city",
            "ship_to_state",
            "ship_to_zip",
            "priority",
        }
        applied: Dict[str, Any] = {}

        new_project_kwargs = {
            "client": owner,
            "parent": None,
            "name": source.name,
            "brief": source.brief,
            "desired_due_date": source.desired_due_date,
            "ship_to_name": source.ship_to_name,
            "ship_to_address": source.ship_to_address,
            "ship_to_city": source.ship_to_city,
            "ship_to_state": source.ship_to_state,
            "ship_to_zip": source.ship_to_zip,
            "priority": source.priority,
            "work_type": source.work_type,
            "delivery_method": source.delivery_method,
        }

        for field in simple_fields:
            if field in diffs and diffs[field] is not None:
                new_project_kwargs[field] = diffs[field]
                applied[field] = diffs[field]

        # Size scaling derived from total_quantity diff
        new_total_qty: Optional[int] = None
        if "total_quantity" in diffs:
            try:
                new_total_qty = int(diffs["total_quantity"])
                applied["total_quantity"] = new_total_qty
            except (TypeError, ValueError):
                new_total_qty = None

        try:
            with transaction.atomic():
                new_project = Project.objects.create(**new_project_kwargs)

                source_items = list(source.merch_items.all())
                old_grand = sum(_sizes_total(m.sizes) for m in source_items) or 1

                for mi in source_items:
                    new_sizes = mi.sizes
                    if new_total_qty and keep_ratios and mi.sizes:
                        old_item_total = _sizes_total(mi.sizes)
                        # Distribute the new grand total by each item's share of the old grand total
                        target_item_total = int(
                            round(new_total_qty * (old_item_total / old_grand))
                        )
                        new_sizes = _scale_sizes(mi.sizes, old_item_total, target_item_total)
                    ProjectMerchItem.objects.create(
                        project=new_project,
                        merch_item=mi.merch_item,
                        brand=mi.brand,
                        sizes=new_sizes,
                        decoration_method=mi.decoration_method,
                    )
        except Exception as exc:
            logger.error("reorder: create failed: %s", exc)
            return {"error": f"Couldn't create reorder: {exc}", "success": False}

        logger.info(
            "[reorder] source=%s → new=%s applied=%s total_qty=%s",
            source.id,
            new_project.id,
            applied,
            new_total_qty,
        )

        return {
            "success": True,
            "mode": "commit",
            "new_project_id": new_project.id,
            "new_project_name": new_project.name,
            "source_project_id": source.id,
            "applied_diffs": applied,
            "message": f"Reorder submitted. Your LFB team will confirm pricing within 1 business day.",
        }

    async def _arun(
        self,
        source_project_id: int,
        confirm: bool = False,
        diffs: Optional[Dict[str, Any]] = None,
        keep_ratios: bool = True,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._run)(
            source_project_id=source_project_id,
            confirm=confirm,
            diffs=diffs,
            keep_ratios=keep_ratios,
        )
