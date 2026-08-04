from __future__ import annotations

import logging

from django.db import transaction

logger = logging.getLogger(__name__)

_CATEGORY_TO_MERCH_ITEM_NAME: dict[str, str] = {
    "shirts": "T-Shirts",
    "hoodies": "Fleece/Outerwear",
    "hats": "Hats",
    "giveaways": "Mugs",
    "socks": "Accessories",
    "spices_domestic": "Accessories",
    "spices_lv": "Accessories",
    "other": "Accessories",
}

_QUOTE_TYPE_WORK_TYPE: dict[str, tuple[str, str]] = {
    # quote_type -> (WorkType.name, WorkType.Category value)
    "merchandise": ("Apparel", "merchandise"),
    "service": ("Logo Design", "design"),
    "mixed": ("Apparel", "merchandise"),
}


def apply_task_template_for_quote(project, quote) -> dict:
    """
    Apply the best-matching task template to a project after quote conversion.

    Idempotent: no-op when tasks already exist on the project.
    """
    from project.models import Task

    if project is None:
        return {"applied": False, "reason": "no_project"}

    if Task.objects.filter(project=project, is_active=True).exists():
        return {"applied": False, "reason": "tasks_already_exist"}

    quote_type = _infer_quote_type(quote)
    if quote_type is None:
        return {"applied": False, "reason": "empty_quote"}

    _enrich_project_from_quote(project, quote, quote_type)

    from ai_agents.tools.project_tools import GetProjectDetailsTool

    project_details = GetProjectDetailsTool()._run(project.pk)
    if "error" in project_details:
        return {"applied": False, "reason": "project_details_error", "error": project_details["error"]}

    template = _select_template(quote_type, project_details)
    if template is None:
        return {"applied": False, "reason": "no_matching_template", "quote_type": quote_type}

    from ai_agents.task_templates import fill_template_with_project_data

    filled = fill_template_with_project_data(template, project_details)
    created = _create_tasks_from_template(project, filled.get("main_tasks") or [], quote_type)

    logger.info(
        "Applied task template '%s' to project %s (quote %s): %s tasks created",
        filled.get("work_type"),
        project.pk,
        quote.code,
        created,
    )
    return {
        "applied": True,
        "quote_type": quote_type,
        "template_work_type": filled.get("work_type"),
        "tasks_created": created,
    }


def _infer_quote_type(quote) -> str | None:
    from quoting.services.proposal_builder import determine_investment_section_type

    has_lines = quote.line_items.exists()
    has_services = quote.service_lines.exists()
    if not has_lines and not has_services:
        return None
    return determine_investment_section_type(quote)


def _select_template(quote_type: str, project_details: dict) -> dict | None:
    from ai_agents.task_templates.template_selector import (
        _get_generic_template,
        get_template_for_project,
    )

    if quote_type == "mixed":
        return _get_generic_template()

    if quote_type not in ("merchandise", "service"):
        return None

    template = get_template_for_project(project_details)
    if template.get("work_type") == "Generic":
        return None
    return template


def enrich_project_from_quote(project, quote, quote_type: str) -> None:
    """Best-effort: set work_type, ship-to, and merch items so template selection works."""
    _enrich_project_from_quote(project, quote, quote_type)


def _enrich_project_from_quote(project, quote, quote_type: str) -> None:
    from project.models.catalog import MerchItem, WorkType
    from project.models.project import ProjectMerchItem

    update_fields: list[str] = []

    if quote.ship_to_address_id:
        address = quote.ship_to_address
        project.ship_to_name = address.name or (quote.client.name if quote.client_id else "")
        project.ship_to_address = address.address_line1
        if address.address_line2:
            project.ship_to_address = f"{address.address_line1}\n{address.address_line2}"
        project.ship_to_city = address.city
        project.ship_to_state = address.state
        project.ship_to_zip = address.postal_code
        update_fields.extend(
            ["ship_to_name", "ship_to_address", "ship_to_city", "ship_to_state", "ship_to_zip"]
        )

    if not project.work_type_id:
        work_type = _resolve_work_type(quote_type)
        if work_type:
            project.work_type = work_type
            update_fields.append("work_type")

    if update_fields:
        update_fields.append("updated_at")
        project.save(update_fields=update_fields)

    if quote_type in ("merchandise", "mixed") and not project.merch_items.exists():
        _seed_merch_items_from_quote(project, quote)


def _resolve_work_type(quote_type: str):
    from project.models.catalog import WorkType

    spec = _QUOTE_TYPE_WORK_TYPE.get(quote_type)
    if not spec:
        return None
    name, category = spec
    work_type = WorkType.objects.filter(category=category, name=name).first()
    if work_type:
        return work_type
    return WorkType.objects.filter(category=category).order_by("order", "name").first()


def _seed_merch_items_from_quote(project, quote) -> None:
    from project.models.catalog import MerchItem
    from project.models.project import ProjectMerchItem

    seen_merch_ids: set[int] = set()
    for line in quote.line_items.all():
        merch_name = _CATEGORY_TO_MERCH_ITEM_NAME.get(
            (line.category or "").lower(), "T-Shirts"
        )
        merch_item = MerchItem.objects.filter(name=merch_name).first()
        if merch_item is None:
            merch_item = MerchItem.objects.order_by("order", "name").first()
        if merch_item is None or merch_item.pk in seen_merch_ids:
            continue
        seen_merch_ids.add(merch_item.pk)
        size_text = line.size or ""
        if line.quantity:
            size_text = f"{size_text}: {line.quantity}".strip(": ")
        ProjectMerchItem.objects.create(
            project=project,
            merch_item=merch_item,
            brand=line.description or "",
            sizes=size_text,
        )


@transaction.atomic
def _create_tasks_from_template(project, main_tasks: list[dict], quote_type: str) -> int:
    from project.constants import TaskStatusChoices, TaskTypeChoices
    from project.models import Task
    from project.services.task_routing import route_task

    task_type = (
        TaskTypeChoices.PRODUCTION
        if quote_type in ("merchandise", "mixed")
        else TaskTypeChoices.DESIGN
    )
    assignee = route_task(task_type)

    created = 0
    order_to_task: dict[int, Task] = {}

    for main_task in sorted(main_tasks, key=lambda t: t.get("order") or 0):
        depends_on = None
        dep_order = main_task.get("depends_on_order")
        if dep_order is not None and dep_order in order_to_task:
            depends_on = order_to_task[dep_order]

        parent = Task.objects.create(
            project=project,
            name=main_task.get("name") or "Task",
            description=main_task.get("description") or "",
            priority=main_task.get("priority") or 3,
            depends_on=depends_on,
            dependent_status=main_task.get("dependent_status") or "completed",
            assignee=assignee,
            is_ai_generated=True,
            status=TaskStatusChoices.AWAITING_APPROVAL,
        )
        created += 1
        task_order = main_task.get("order")
        if task_order is not None:
            order_to_task[task_order] = parent

        for subtask in main_task.get("subtasks") or []:
            Task.objects.create(
                project=project,
                name=subtask.get("name") or "Subtask",
                description=subtask.get("description") or "",
                priority=subtask.get("priority") or 3,
                parent=parent,
                assignee=assignee,
                is_ai_generated=True,
                status=TaskStatusChoices.AWAITING_APPROVAL,
            )
            created += 1

    return created
