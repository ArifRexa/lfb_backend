"""
Fireflies context extraction prompt loader (Phase 1 stub).

Builds object-specific context strings and formats DB-backed SystemPromptTemplate
bodies. Does not call LLMs or run extraction.
"""

from __future__ import annotations

from ai_agents.models import Badge, SystemPromptTemplate
from client.models import Order as ClientOrder
from project.models import Project, Task
from quoting.models import Proposal

PROMPT_KEY_BASE = "fireflies_context_extract_base"

PROMPT_KEY_BY_MODEL = {
    Badge: "fireflies_context_extract_badge",
    Task: "fireflies_context_extract_task",
    Project: "fireflies_context_extract_project",
    ClientOrder: "fireflies_context_extract_co",
    Proposal: "fireflies_context_extract_proposal",
}


def build_context_for_object(obj) -> str | None:
    """Return a short context string for prompt `{context}` substitution."""
    if isinstance(obj, Badge):
        return _badge_context(obj)
    if isinstance(obj, Task):
        return _task_context(obj)
    if isinstance(obj, Project):
        return _project_context(obj)
    if isinstance(obj, ClientOrder):
        return _order_context(obj)
    if isinstance(obj, Proposal):
        return _proposal_context(obj)
    return None


def get_extraction_prompt_for_object(obj) -> str | None:
    """
    Return the combined base + type-specific extraction prompt for ``obj``.

    Returns ``None`` when the object type is unsupported or required templates
    are missing from the database.
    """
    key = PROMPT_KEY_BY_MODEL.get(type(obj))
    if not key:
        # Proxy / multi-table subclasses (e.g. ActionItemBadge) inherit Badge
        for model, prompt_key in PROMPT_KEY_BY_MODEL.items():
            if isinstance(obj, model):
                key = prompt_key
                break
    if not key:
        return None

    base = SystemPromptTemplate.get_active(PROMPT_KEY_BASE)
    typed = SystemPromptTemplate.get_active(key)
    if not base or not typed:
        return None

    context = build_context_for_object(obj)
    if context is None:
        return None

    formatted = typed.replace("{context}", context)
    return f"{base.strip()}\n\n{formatted.strip()}"


def _badge_context(badge: Badge) -> str:
    description = (badge.description or "").strip() or "(no description)"
    parts = [f'description="{description}"']
    if badge.rule_key:
        parts.append(f"rule_key={badge.rule_key}")
    return "; ".join(parts)


def _task_context(task: Task) -> str:
    assignee_name = ""
    if task.assignee_id and task.assignee:
        assignee_name = task.assignee.name or task.assignee.email or ""
    client_name = ""
    if task.project_id and task.project and task.project.client_id:
        client = task.project.client
        client_name = client.name or client.email or ""
    return (
        f"name={task.name or '(untitled)'}; "
        f"status={task.status or ''}; "
        f"assigned_to={assignee_name or 'unassigned'}; "
        f"client={client_name or 'unknown'}"
    )


def _project_context(project: Project) -> str:
    client_name = ""
    if project.client_id and project.client:
        client_name = project.client.name or project.client.email or ""
    task_names = list(
        project.tasks.exclude(status__in=["completed", "cancelled", "archived"])
        .order_by("id")
        .values_list("name", flat=True)[:25]
    )
    if task_names:
        task_list = "; ".join(task_names)
    else:
        task_list = "(no active tasks)"
    return (
        f"name={project.name}; "
        f"client={client_name or 'unknown'}; "
        f"active_tasks=[{task_list}]"
    )


def _order_context(order: ClientOrder) -> str:
    code = getattr(order, "code", None) or f"id={order.pk}"
    client_name = ""
    if order.client_id and order.client:
        client_name = order.client.name or order.client.email or ""
    return (
        f"code={code}; "
        f"status={order.status or ''}; "
        f"client={client_name or 'unknown'}"
    )


def _proposal_context(proposal: Proposal) -> str:
    client_label = ""
    if proposal.client_id and proposal.client:
        client_label = proposal.client.name or proposal.client.email or ""
    if not client_label:
        client_label = proposal.client_email or "unknown"
    title = (proposal.title or "").strip() or "(untitled)"
    return f"client={client_label}; title={title}"
