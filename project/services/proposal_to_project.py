"""
Proposal → Project handoff.

Called when a `ProjectProposal` transitions to WON. Creates a Project, seeds
initial Tasks from the latest ProposalVersion (product lines for merchandise,
phases for design/dev), links `proposal.project`, and triggers badge rules.

Idempotent: if `proposal.project_id` is already set, returns the existing
project without creating a duplicate.
"""

from __future__ import annotations

from django.db import transaction

from project.constants import OpportunityTypeChoices, TaskTypeChoices
from project.models import Project, Task, WorkType
from project.services.task_routing import route_task



# Proposal type → WorkType.Category. A WorkType within the chosen category
# is picked by first-seeded order; if none are seeded for that category the
# project's work_type is left null (the field is nullable).
_PROPOSAL_TYPE_TO_WORK_TYPE_CATEGORY: dict[str, str | None] = {
    OpportunityTypeChoices.MERCHANDISE: WorkType.Category.MERCHANDISE,
    OpportunityTypeChoices.DESIGN: WorkType.Category.DESIGN,
    OpportunityTypeChoices.PRINT: WorkType.Category.DESIGN,
    OpportunityTypeChoices.BRANDING: WorkType.Category.DESIGN,
    OpportunityTypeChoices.WEBSITE: WorkType.Category.DIGITAL,
    OpportunityTypeChoices.PHOTOGRAPHY: WorkType.Category.DESIGN,
    OpportunityTypeChoices.OTHER: None,
}


def _resolve_work_type(proposal) -> WorkType | None:
    category = _PROPOSAL_TYPE_TO_WORK_TYPE_CATEGORY.get(proposal.proposal_type)
    if not category:
        return None
    return WorkType.objects.filter(category=category).order_by("order", "name").first()


def _merch_task_description(item: dict) -> str:
    parts: list[str] = []
    if item.get("source"):
        parts.append(f"Source: {item['source']}")
    if item.get("formula_display"):
        parts.append(f"Pricing: {item['formula_display']}")
    if item.get("unit_price") not in (None, "", "0"):
        parts.append(f"Unit price: ${item['unit_price']}")
    if item.get("line_total") not in (None, "", "0"):
        parts.append(f"Line total: ${item['line_total']}")
    return " | ".join(parts)


def _phase_task_description(phase: dict) -> str:
    parts: list[str] = []
    if phase.get("description"):
        parts.append(phase["description"])
    includes = phase.get("includes") or []
    if includes:
        parts.append("Includes:\n" + "\n".join(f"- {s}" for s in includes))
    if phase.get("deliverable"):
        parts.append(f"Deliverable: {phase['deliverable']}")
    if phase.get("fee") not in (None, "", "0"):
        parts.append(f"Fee: ${phase['fee']}")
    return "\n\n".join(parts)


def _build_tasks_from_merchandise(project, line_items: list[dict]) -> list[Task]:
    # Route all merchandise tasks to production lead once (shared assignee across line items)
    production_assignee = route_task(TaskTypeChoices.PRODUCTION)
    tasks: list[Task] = []
    for item in line_items:
        if not isinstance(item, dict):
            continue
        # Skip non-product meta entries if the list ever includes them.
        if item.get("type") and item["type"] != "product":
            continue
        qty = item.get("quantity") or item.get("qty") or 0
        product = item.get("product") or item.get("category") or "Item"
        task_name = f"{product} × {qty}" if qty else product
        tasks.append(
            Task.objects.create(
                project=project,
                name=task_name,
                description=_merch_task_description(item),
                assignee=production_assignee,
            )
        )
    return tasks


def _build_tasks_from_phases(project, phases: list[dict]) -> list[Task]:
    # Route each phase independently so load-balancing applies per task
    tasks: list[Task] = []
    for phase in phases:
        if not isinstance(phase, dict):
            continue
        design_assignee = route_task(TaskTypeChoices.DESIGN)
        tasks.append(
            Task.objects.create(
                project=project,
                name=phase.get("name") or "Phase",
                description=_phase_task_description(phase),
                assignee=design_assignee,
            )
        )
    return tasks


def _extract_merchandise_line_items(version) -> list[dict]:
    """The pricing service stores a dict with a 'line_items' key. Older or
    manual versions may store a plain list. Accept both."""
    payload = version.line_items
    if isinstance(payload, dict):
        return payload.get("line_items") or []
    if isinstance(payload, list):
        return payload
    return []


@transaction.atomic
def handoff_proposal_to_project(proposal, user=None, session=None) -> Project:
    """
    Create the Project for a won proposal. Idempotent.

    Returns the Project (new or pre-existing). Raises ValueError if the
    proposal has no client (neither direct FK nor through a project).
    """
    if proposal.project_id:
        return proposal.project

    client = proposal.effective_client
    if client is None:
        raise ValueError(
            f"Proposal {proposal.pk} has no client; cannot create project."
        )

    version = proposal.latest_version
    name = (
        proposal.title
        or (getattr(version, "proposal_title", "") if version else "")
        or f"Proposal {proposal.pk}"
    )
    description = getattr(version, "scope_notes", "") if version else ""

    project = Project(
        client=client,
        name=name,
        description=description,
        est_end_date=proposal.est_delivery_date,
        num_allowed_task_revisions=proposal.num_allowed_task_revisions,
        work_type=_resolve_work_type(proposal),
    )
    project.save()

    if version is not None:
        if proposal.proposal_type == OpportunityTypeChoices.MERCHANDISE:
            _build_tasks_from_merchandise(
                project, _extract_merchandise_line_items(version)
            )
        elif version.phases:
            _build_tasks_from_phases(project, list(version.phases))

    proposal.project = project
    proposal.save(update_fields=["project"])

    # Badge rules — non-fatal. If the engine isn't importable or misbehaves
    # we still want the handoff to succeed.
    try:
        from ai_agents.services.badge_rules import BadgeRulesEngine

        BadgeRulesEngine().evaluate_object(project)
    except Exception:
        pass

    return project
