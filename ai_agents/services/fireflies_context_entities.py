"""
Resolve Scout target objects and collect related entity refs for Fireflies suggestions.

Phase 1: deterministic FK walks only — no transcript or company matching.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist

from integration.models import MatchedEntityType
from user.constants import UserRoleChoices

SUPPORTED_TARGETS: dict[tuple[str, str], type] = {}


def _register_targets() -> dict[tuple[str, str], type]:
    from ai_agents.models import Badge
    from client.models import Order as ClientOrder
    from project.models import Project, Task
    from quoting.models import Proposal

    return {
        ("ai_agents", "badge"): Badge,
        ("project", "task"): Task,
        ("project", "project"): Project,
        ("client", "order"): ClientOrder,
        ("quoting", "proposal"): Proposal,
    }


def get_supported_targets() -> dict[tuple[str, str], type]:
    global SUPPORTED_TARGETS
    if not SUPPORTED_TARGETS:
        SUPPORTED_TARGETS = _register_targets()
    return SUPPORTED_TARGETS


class UnsupportedTargetError(ValueError):
    """Raised when app_label/content_type is not in the Phase 1 registry."""


class TargetObjectNotFoundError(ObjectDoesNotExist):
    """Raised when the target object id does not exist."""


@dataclass(frozen=True)
class EntityRef:
    """Related entity or email used to overlap participant index rows."""

    kind: str  # "entity" or "email"
    entity_type: str | None = None
    entity_id: int | None = None
    email: str | None = None

    def __post_init__(self) -> None:
        if self.kind == "entity":
            if not self.entity_type or self.entity_id is None:
                raise ValueError("entity refs require entity_type and entity_id")
        elif self.kind == "email":
            if not self.email:
                raise ValueError("email refs require email")
        else:
            raise ValueError(f"unknown EntityRef kind: {self.kind}")


def resolve_target_object(app_label: str, model: str, object_id: int):
    """Load a supported Scout object by app label, model name, and primary key."""
    key = (app_label.lower(), model.lower())
    targets = get_supported_targets()
    if key not in targets:
        raise UnsupportedTargetError(
            f"Unsupported target type: {app_label}.{model}"
        )

    model_class = targets[key]
    try:
        return model_class.objects.get(pk=object_id)
    except model_class.DoesNotExist as exc:
        raise TargetObjectNotFoundError(
            f"{app_label}.{model} with id={object_id} does not exist"
        ) from exc


def resolve_target_content_type(app_label: str, model: str) -> ContentType:
    key = (app_label.lower(), model.lower())
    if key not in get_supported_targets():
        raise UnsupportedTargetError(
            f"Unsupported target type: {app_label}.{model}"
        )
    return ContentType.objects.get(app_label=key[0], model=key[1])


def collect_related_entity_refs(obj) -> set[EntityRef]:
    """Collect staff/client/vendor/email refs reachable from a supported target."""
    if obj is None:
        return set()

    from ai_agents.models import Badge
    from client.models import Order as ClientOrder
    from project.models import Project, Task
    from quoting.models import Proposal

    if isinstance(obj, Badge):
        refs = collect_related_entity_refs(obj.parent_object)
        parent = obj.parent_object
        from purchase_order.models import Order as PurchaseOrder

        if isinstance(parent, PurchaseOrder):
            refs |= _refs_from_vendor(parent.vendor)
            if parent.sale_order_id and parent.sale_order.client_id:
                refs |= _refs_from_user(parent.sale_order.client)
        return refs

    if isinstance(obj, Task):
        refs = set()
        if obj.project_id:
            refs |= _refs_from_project(obj.project)
        refs |= _refs_from_user(obj.assignee)
        return refs

    if isinstance(obj, Project):
        return _refs_from_project(obj)

    if isinstance(obj, ClientOrder):
        refs = set()
        refs |= _refs_from_user(obj.client)
        if obj.project_id:
            refs |= _refs_from_project(obj.project)
        refs |= _refs_from_users(obj.staffs.all())
        return refs

    if isinstance(obj, Proposal):
        refs = _refs_from_user(obj.client)
        if obj.client_email:
            refs.add(EntityRef(kind="email", email=obj.client_email.strip().lower()))
        return refs

    return set()


def _refs_from_project(project) -> set[EntityRef]:
    refs = _refs_from_user(getattr(project, "client", None))
    refs |= _refs_from_users(getattr(project, "assignees", None))
    return refs


def _refs_from_users(users: Iterable | None) -> set[EntityRef]:
    refs: set[EntityRef] = set()
    if users is None:
        return refs
    if hasattr(users, "all"):
        users = users.all()
    for user in users:
        refs |= _refs_from_user(user)
    return refs


def _refs_from_user(user) -> set[EntityRef]:
    refs: set[EntityRef] = set()
    if not user:
        return refs

    if getattr(user, "role", None) == UserRoleChoices.CLIENT:
        refs.add(
            EntityRef(
                kind="entity",
                entity_type=MatchedEntityType.CLIENT_USER,
                entity_id=user.id,
            )
        )
        profile = getattr(user, "client_profile", None)
        if profile is not None:
            refs.add(
                EntityRef(
                    kind="entity",
                    entity_type=MatchedEntityType.CLIENT_PROFILE,
                    entity_id=profile.id,
                )
            )
            if profile.email:
                refs.add(
                    EntityRef(kind="email", email=profile.email.strip().lower())
                )
    else:
        refs.add(
            EntityRef(
                kind="entity",
                entity_type=MatchedEntityType.USER,
                entity_id=user.id,
            )
        )

    if user.email:
        refs.add(EntityRef(kind="email", email=user.email.strip().lower()))

    return refs


def _refs_from_vendor(vendor) -> set[EntityRef]:
    refs: set[EntityRef] = set()
    if not vendor:
        return refs
    refs.add(
        EntityRef(
            kind="entity",
            entity_type=MatchedEntityType.VENDOR,
            entity_id=vendor.id,
        )
    )
    for attr in ("email", "primary_contact_email"):
        value = getattr(vendor, attr, None)
        if value:
            refs.add(EntityRef(kind="email", email=str(value).strip().lower()))
    return refs
