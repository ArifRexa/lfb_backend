"""
Object resolution engine for Fireflies context injection (Phase 2 §2a–2c).

Scores Scout object candidates for each extracted item using text similarity,
status compatibility, client scope, recency, and transcript context.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from django.contrib.contenttypes.models import ContentType

from ai_agents.models import Badge
from client.models import Order as ClientOrder
from project.constants import TaskStatusChoices
from project.models import Project, Task
from purchase_order.models import Order as PurchaseOrder
from quoting.models import Proposal
from social.constants import ContentStatusChoices, ConceptStatusChoices
from social.models import Concept, ContentItem

HIGH_CONFIDENCE = 0.75
AUTO_SELECT_THRESHOLD = 0.60
CLOSE_MATCH_GAP = 0.10

MATCHABLE_MODELS = {
  ("project", "task"): Task,
  ("project", "project"): Project,
  ("client", "order"): ClientOrder,
  ("quoting", "proposal"): Proposal,
  ("ai_agents", "badge"): Badge,
    ("purchase_order", "order"): PurchaseOrder,
    ("social", "contentitem"): ContentItem,
    ("social", "concept"): Concept,
}

ENTITY_TYPE_LABELS: dict[tuple[str, str], str] = {
    ("project", "project"): "Project",
    ("project", "task"): "Task",
    ("client", "order"): "Client Order (CO)",
    ("quoting", "proposal"): "Proposal",
    ("ai_agents", "badge"): "Badge",
    ("purchase_order", "order"): "Purchase Order",
    ("social", "contentitem"): "Content Item",
    ("social", "concept"): "Concept",
}


def entity_type_label_for(app_label: str, content_type: str) -> str:
    key = (app_label, content_type)
    if key in ENTITY_TYPE_LABELS:
        return ENTITY_TYPE_LABELS[key]
    return content_type.replace("_", " ").title()


@dataclass(frozen=True)
class ObjectCandidate:
    app_label: str
    content_type: str
    object_id: int
    display_name: str
    score: float
    status: str | None = None

    def as_dict(self) -> dict:
        tier = confidence_tier(self.score)
        return {
            "app_label": self.app_label,
            "content_type": self.content_type,
            "object_id": self.object_id,
            "display_name": self.display_name,
            "entity_type_label": entity_type_label_for(
                self.app_label,
                self.content_type,
            ),
            "confidence": round(self.score, 3),
            "confidence_tier": tier,
        }


def confidence_tier(score: float) -> str:
    if score >= HIGH_CONFIDENCE:
        return "high"
    if score >= AUTO_SELECT_THRESHOLD:
        return "medium"
    return "low"


class FirefliesContextMatchingService:
    """Match extracted items to Scout objects and assign routing groups."""

    @classmethod
    def enrich_injection_items(cls, injection) -> int:
        target = injection.target_object
        if not target:
            return 0

        target_key = (
            injection.content_type.app_label,
            injection.content_type.model,
        )
        scope = cls._scope_from_injection(injection)
        candidates = cls._build_candidate_pool(target, scope)
        items = list(injection.extracted_items or [])
        if not items:
            return 0

        context_terms = cls._build_transcript_context(items)
        enriched: list[dict] = []

        for item in items:
            if item.get("action_key") == "skip" and item.get("applied_at"):
                enriched.append(item)
                continue
            reference = (
                item.get("reference_text") or item.get("statement") or ""
            ).strip()
            scored = cls._score_candidates(
                reference=reference,
                action_type=item.get("action_type") or "information",
                candidates=candidates,
                context_terms=context_terms,
            )
            match_candidates = [c.as_dict() for c in scored[:3]]
            top = scored[0] if scored else None
            matched_object = top.as_dict() if top and top.score >= AUTO_SELECT_THRESHOLD else None

            routing_group = cls._routing_group(
                matched_object=matched_object,
                target_key=target_key,
            )
            client_scope = cls._resolve_client_scope(
                matched_object=matched_object,
                item=item,
                injection=injection,
            )
            enriched_item = dict(item)
            enriched_item["match_candidates"] = match_candidates
            enriched_item["matched_object"] = matched_object
            enriched_item["routing_group"] = routing_group
            enriched_item["client_scope"] = client_scope
            if item.get("audio_quality_low"):
                enriched_item["low_audio_note"] = (
                    "Audio quality was low for this portion. Please verify."
                )
            enriched.append(enriched_item)

        # Later timestamps first for conflicting statements (spec §6.1)
        enriched.sort(
            key=lambda i: (
                i.get("timestamp_seconds") or 0,
                i.get("timestamp") or "",
            ),
            reverse=True,
        )

        injection.extracted_items = enriched
        injection.save(update_fields=["extracted_items", "updated_at"])
        return len(enriched)

    @classmethod
    def _scope_from_injection(cls, injection) -> dict:
        meta = injection.metadata or {}
        scope = meta.get("scope") or {}
        meeting = injection.meeting
        participants = meeting.participants or []
        attendee_names = scope.get("attendee_names") or []
        if not attendee_names and participants:
            for p in participants:
                if isinstance(p, dict) and p.get("name"):
                    attendee_names.append(p["name"])
                elif isinstance(p, str):
                    attendee_names.append(p)
        return {
            "client_profile_id": scope.get("client_profile_id"),
            "project_id": scope.get("project_id"),
            "attendee_names": attendee_names,
        }

    @classmethod
    def _build_candidate_pool(cls, target, scope: dict) -> list[ObjectCandidate]:
        pool: list[ObjectCandidate] = []
        seen: set[tuple[str, str, int]] = set()

        def add_candidate(
            obj,
            app_label: str,
            model: str,
            display_name: str,
            status: str | None = None,
        ):
            key = (app_label, model, obj.pk)
            if key in seen:
                return
            seen.add(key)
            pool.append(
                ObjectCandidate(
                    app_label=app_label,
                    content_type=model,
                    object_id=obj.pk,
                    display_name=display_name,
                    score=0.0,
                    status=status,
                ),
            )

        project_ids: set[int] = set()
        if scope.get("project_id"):
            project_ids.add(int(scope["project_id"]))

        if isinstance(target, Project):
            project_ids.add(target.pk)
            add_candidate(target, "project", "project", target.name or f"Project {target.pk}")
        elif isinstance(target, Task) and target.project_id:
            project_ids.add(target.project_id)
        elif isinstance(target, ClientOrder) and target.project_id:
            project_ids.add(target.project_id)
        elif isinstance(target, Badge):
            parent = target.parent_object
            if isinstance(parent, Project):
                project_ids.add(parent.pk)
            elif isinstance(parent, Task) and parent.project_id:
                project_ids.add(parent.project_id)
            elif isinstance(parent, ClientOrder) and parent.project_id:
                project_ids.add(parent.project_id)
            elif isinstance(parent, PurchaseOrder):
                code = getattr(parent, "code", None) or parent.pk
                add_candidate(
                    parent,
                    "purchase_order",
                    "order",
                    f"PO-{code}",
                    status=str(parent.status),
                )
                if parent.sale_order_id and parent.sale_order.client_id:
                    client_user = parent.sale_order.client
                    if parent.sale_order.project_id:
                        project_ids.add(parent.sale_order.project_id)
            add_candidate(
                target,
                "ai_agents",
                "badge",
                (target.description or "")[:120],
                status="open" if not target.is_resolved else "resolved",
            )

        client_user = None
        if isinstance(target, Project) and target.client_id:
            client_user = target.client
        elif isinstance(target, Task) and target.project and target.project.client_id:
            client_user = target.project.client
        elif isinstance(target, ClientOrder) and target.client_id:
            client_user = target.client
        elif isinstance(target, Proposal) and target.client_id:
            client_user = target.client

        for project_id in project_ids:
            try:
                project = Project.objects.get(pk=project_id)
            except Project.DoesNotExist:
                continue
            add_candidate(
                project,
                "project",
                "project",
                project.name or f"Project {project.pk}",
            )
            tasks = Task.objects.filter(project_id=project_id).exclude(
                status=TaskStatusChoices.ARCHIVED,
            )[:50]
            for task in tasks:
                add_candidate(
                    task,
                    "project",
                    "task",
                    task.name or f"Task {task.pk}",
                    status=task.status,
                )
            badges = Badge.objects.filter(
                content_type=ContentType.objects.get_for_model(Project),
                object_id=project_id,
            ).filter(resolved_at__isnull=True)[:30]
            for badge in badges:
                add_candidate(
                    badge,
                    "ai_agents",
                    "badge",
                    (badge.description or "")[:120],
                    status="open",
                )
            for order in ClientOrder.objects.filter(project_id=project_id)[:20]:
                code = getattr(order, "code", None) or f"CO-{order.pk}"
                add_candidate(
                    order,
                    "client",
                    "order",
                    f"{code}",
                    status=order.status,
                )

        if client_user:
            for content_item in ContentItem.objects.filter(
                client=client_user,
            ).exclude(status=ContentStatusChoices.DEPLOYED)[:30]:
                add_candidate(
                    content_item,
                    "social",
                    "contentitem",
                    content_item.title,
                    status=content_item.status,
                )
            for concept in Concept.objects.filter(
                client=client_user,
                status__in=[
                    ConceptStatusChoices.PREVIEW_READY,
                    ConceptStatusChoices.SENT,
                    ConceptStatusChoices.SCOPED,
                    ConceptStatusChoices.SELECTED,
                ],
            )[:20]:
                add_candidate(
                    concept,
                    "social",
                    "concept",
                    concept.title,
                    status=concept.status,
                )
            for proposal in Proposal.objects.filter(client=client_user)[:15]:
                add_candidate(
                    proposal,
                    "quoting",
                    "proposal",
                    proposal.title or proposal.code or f"Proposal {proposal.pk}",
                    status=proposal.status,
                )
            for order in PurchaseOrder.objects.filter(
                sale_order__client=client_user,
            )[:20]:
                code = getattr(order, "code", None) or order.pk
                add_candidate(
                    order,
                    "purchase_order",
                    "order",
                    f"PO-{code}",
                    status=str(order.status),
                )

        if isinstance(target, Task):
            add_candidate(
                target,
                "project",
                "task",
                target.name or f"Task {target.pk}",
                status=target.status,
            )
        if isinstance(target, ClientOrder):
            code = getattr(target, "code", None) or f"CO-{target.pk}"
            add_candidate(target, "client", "order", str(code), status=target.status)
        if isinstance(target, Proposal):
            add_candidate(
                target,
                "quoting",
                "proposal",
                target.title or target.code or f"Proposal {target.pk}",
                status=target.status,
            )

        return pool

    @classmethod
    def _score_candidates(
        cls,
        *,
        reference: str,
        action_type: str,
        candidates: list[ObjectCandidate],
        context_terms: set[str],
    ) -> list[ObjectCandidate]:
        if not reference:
            return []
        ref_tokens = cls._tokenize(reference)
        ctx_tokens = cls._tokenize(" ".join(context_terms))
        scored: list[ObjectCandidate] = []

        for cand in candidates:
            name_tokens = cls._tokenize(cand.display_name)
            text_sim = SequenceMatcher(
                None,
                reference.lower(),
                cand.display_name.lower(),
            ).ratio()
            token_overlap = len(ref_tokens & name_tokens) / max(len(ref_tokens), 1)
            context_overlap = len(ref_tokens & ctx_tokens) / max(len(ref_tokens), 1)
            status_bonus = cls._status_bonus(action_type, cand)
            recency_bonus = 0.05  # flat small bonus for pool members

            score = (
                0.45 * text_sim
                + 0.30 * token_overlap
                + 0.15 * context_overlap
                + status_bonus
                + recency_bonus
            )
            score = min(1.0, max(0.0, score))
            scored.append(
                ObjectCandidate(
                    app_label=cand.app_label,
                    content_type=cand.content_type,
                    object_id=cand.object_id,
                    display_name=cand.display_name,
                    score=score,
                    status=cand.status,
                ),
            )

        scored.sort(key=lambda c: c.score, reverse=True)
        return scored

    @classmethod
    def _status_bonus(cls, action_type: str, cand: ObjectCandidate) -> float:
        status = (cand.status or "").lower()
        if action_type in ("approval", "status_change") and cand.content_type == "task":
            if status in (
                TaskStatusChoices.IN_PROGRESS,
                TaskStatusChoices.PENDING,
                TaskStatusChoices.AWAITING_APPROVAL,
            ):
                return 0.1
            if status == TaskStatusChoices.COMPLETED:
                return -0.15
        if action_type == "vendor_confirmation" and cand.content_type == "order":
            if cand.app_label == "purchase_order":
                return 0.1
        return 0.0

    @classmethod
    def _routing_group(
        cls,
        *,
        matched_object: dict | None,
        target_key: tuple[str, str],
    ) -> str:
        if not matched_object:
            return "unmatched"
        if (
            matched_object["app_label"] == target_key[0]
            and matched_object["content_type"] == target_key[1]
        ):
            return "current_target"
        return "sibling"

    @classmethod
    def _build_transcript_context(cls, items: list[dict]) -> set[str]:
        terms: set[str] = set()
        for item in items:
            for field in ("reference_text", "statement"):
                terms |= cls._tokenize(str(item.get(field) or ""))
        return terms

    @classmethod
    def _tokenize(cls, text: str) -> set[str]:
        return {
            t
            for t in re.findall(r"[a-z0-9]+", text.lower())
            if len(t) > 2
        }

    @classmethod
    def _resolve_client_scope(
        cls,
        *,
        matched_object: dict | None,
        item: dict,
        injection,
    ) -> dict:
        """Infer client scope for multi-client meeting grouping (spec §6.2)."""
        label = (item.get("client_name_hint") or "").strip()
        profile_id = None
        client_user_id = None

        if matched_object:
            resolved = cls._client_from_matched_object(matched_object)
            if resolved:
                return resolved

        if label:
            from client.models import ClientProfile

            profile = ClientProfile.objects.filter(
                company_name__icontains=label,
            ).first()
            if profile:
                profile_id = profile.id
                label = profile.company_name or label
                if profile.user_id:
                    client_user_id = profile.user_id

        if not label:
            hint = cls._client_hint_from_statement(item)
            if hint:
                from client.models import ClientProfile

                profile = ClientProfile.objects.filter(
                    company_name__icontains=hint,
                ).first()
                if profile:
                    profile_id = profile.id
                    label = profile.company_name or hint
                    client_user_id = profile.user_id

        scope_meta = (injection.metadata or {}).get("scope") or {}
        if not profile_id and scope_meta.get("client_profile_id"):
            profile_id = scope_meta["client_profile_id"]
            from client.models import ClientProfile

            profile = ClientProfile.objects.filter(pk=profile_id).first()
            if profile:
                label = profile.company_name or label
                client_user_id = profile.user_id

        return {
            "client_profile_id": profile_id,
            "client_user_id": client_user_id,
            "client_label": label or "Unknown client",
        }

    @classmethod
    def _client_from_matched_object(cls, matched_object: dict) -> dict | None:
        app_label = matched_object.get("app_label")
        model = matched_object.get("content_type")
        object_id = matched_object.get("object_id")
        if not app_label or not model or not object_id:
            return None

        try:
            if app_label == "project" and model == "project":
                project = Project.objects.select_related("client").get(pk=object_id)
                if project.client_id:
                    profile = getattr(project.client, "client_profile", None)
                    return {
                        "client_profile_id": profile.id if profile else None,
                        "client_user_id": project.client_id,
                        "client_label": project.client.name or "Client",
                    }
            if app_label == "project" and model == "task":
                task = Task.objects.select_related("project__client").get(pk=object_id)
                if task.project and task.project.client_id:
                    client = task.project.client
                    profile = getattr(client, "client_profile", None)
                    return {
                        "client_profile_id": profile.id if profile else None,
                        "client_user_id": client.id,
                        "client_label": client.name or "Client",
                    }
            if app_label == "client" and model == "order":
                order = ClientOrder.objects.select_related("client").get(pk=object_id)
                if order.client_id:
                    profile = getattr(order.client, "client_profile", None)
                    return {
                        "client_profile_id": profile.id if profile else None,
                        "client_user_id": order.client_id,
                        "client_label": order.client.name or "Client",
                    }
            if app_label == "quoting" and model == "proposal":
                proposal = Proposal.objects.select_related("client").get(pk=object_id)
                if proposal.client_id:
                    profile = getattr(proposal.client, "client_profile", None)
                    return {
                        "client_profile_id": profile.id if profile else None,
                        "client_user_id": proposal.client_id,
                        "client_label": proposal.client.name or "Client",
                    }
            if app_label == "purchase_order" and model == "order":
                po = PurchaseOrder.objects.select_related(
                    "sale_order__client",
                ).get(pk=object_id)
                if po.sale_order and po.sale_order.client_id:
                    client = po.sale_order.client
                    profile = getattr(client, "client_profile", None)
                    return {
                        "client_profile_id": profile.id if profile else None,
                        "client_user_id": client.id,
                        "client_label": client.name or "Client",
                    }
            if app_label == "social" and model == "contentitem":
                ci = ContentItem.objects.select_related("client").get(pk=object_id)
                profile = getattr(ci.client, "client_profile", None)
                return {
                    "client_profile_id": profile.id if profile else None,
                    "client_user_id": ci.client_id,
                    "client_label": ci.client.name or "Client",
                }
            if app_label == "social" and model == "concept":
                concept = Concept.objects.select_related("client").get(pk=object_id)
                profile = getattr(concept.client, "client_profile", None)
                return {
                    "client_profile_id": profile.id if profile else None,
                    "client_user_id": concept.client_id,
                    "client_label": concept.client.name or "Client",
                }
        except Exception:
            return None
        return None

    @classmethod
    def _client_hint_from_statement(cls, item: dict) -> str | None:
        """Lightweight keyword hints for multi-client meetings (HBs vs MSB etc.)."""
        text = " ".join(
            [
                str(item.get("statement") or ""),
                str(item.get("reference_text") or ""),
            ],
        ).lower()
        hints = {
            "hattie": "Hattie",
            "hbs": "Hattie",
            "nashville store": "Hattie",
            "msb": "MSB",
            "wine bar": "MSB",
            "mccauley": "MSB",
        }
        for keyword, hint in hints.items():
            if keyword in text:
                return hint
        return None

    @classmethod
    def resolve_project(cls, injection, matched_object: dict | None) -> Project | None:
        """Resolve a Project for context actions from match or injection target."""
        if matched_object:
            if matched_object.get("content_type") == "project":
                return Project.objects.filter(pk=matched_object["object_id"]).first()
            if matched_object.get("content_type") == "task":
                task = Task.objects.filter(pk=matched_object["object_id"]).first()
                return task.project if task else None
        target = injection.target_object
        if isinstance(target, Project):
            return target
        if isinstance(target, Task):
            return target.project
        if isinstance(target, ClientOrder):
            return target.project
        if isinstance(target, Badge):
            parent = target.parent_object
            if isinstance(parent, Project):
                return parent
            if isinstance(parent, Task):
                return parent.project
        meta = injection.metadata or {}
        project_id = (meta.get("scope") or {}).get("project_id")
        if project_id:
            return Project.objects.filter(pk=project_id).first()
        return None
