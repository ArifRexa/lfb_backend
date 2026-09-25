"""
Validate Fireflies context apply selections against server-generated proposals and scope.

Apply never trusts client-supplied matched_object or action_key without checking
proposed_actions and match_candidates on the stored extracted item.
"""

from __future__ import annotations

from ai_agents.services.fireflies_context_matching import (
    FirefliesContextMatchingService,
)
from project.models import Project

ACTIONS_WITHOUT_MATCHED_OBJECT = frozenset(
    {
        "create_task",
        "create_follow_up",
        "create_upsell_opportunity",
    },
)


class ApplyValidationError(ValueError):
    """Raised when an apply selection fails server-side validation."""


def _object_key(obj: dict | None) -> tuple[str, str, int] | None:
    if not obj:
        return None
    app_label = obj.get("app_label")
    model = obj.get("content_type")
    object_id = obj.get("object_id")
    if not app_label or not model or object_id is None:
        return None
    return (str(app_label), str(model), int(object_id))


def _candidate_keys(item: dict) -> set[tuple[str, str, int]]:
    keys: set[tuple[str, str, int]] = set()
    for candidate in item.get("match_candidates") or []:
        key = _object_key(candidate)
        if key:
            keys.add(key)
    return keys


def _allowed_action_keys(item: dict) -> set[str]:
    return {
        str(p.get("action_key"))
        for p in (item.get("proposed_actions") or [])
        if p.get("action_key")
    }


def _is_notes_project_picker(
    action_key: str,
    client_key: tuple[str, str, int] | None,
) -> bool:
    if action_key != "add_to_project_notes" or not client_key:
        return False
    return client_key[0] == "project" and client_key[1] == "project"


def _expected_client_profile_ids(injection, item: dict) -> set[int]:
    ids: set[int] = set()
    scope_meta = (injection.metadata or {}).get("scope") or {}
    if scope_meta.get("client_profile_id"):
        ids.add(int(scope_meta["client_profile_id"]))
    item_scope = item.get("client_scope") or {}
    if item_scope.get("client_profile_id"):
        ids.add(int(item_scope["client_profile_id"]))
    return ids


def validate_apply_selection(
    injection,
    source_item: dict,
    selection: dict,
) -> dict | None:
    """
    Validate and resolve the matched_object for an apply selection.

    Returns the matched_object dict to use for execution (may normalize from
    server item when the client omits it). Raises ApplyValidationError on
    invalid action, match, or client scope.
    """
    action_key = (selection.get("action_key") or "").strip()
    if not action_key:
        raise ApplyValidationError("action_key is required")

    if action_key == "skip":
        return None

    allowed_actions = _allowed_action_keys(source_item)
    if action_key not in allowed_actions:
        raise ApplyValidationError(
            f"action_key '{action_key}' was not proposed for this item",
        )

    if action_key in ACTIONS_WITHOUT_MATCHED_OBJECT:
        client_matched = selection.get("matched_object")
        if client_matched:
            _validate_matched_object_scope(injection, source_item, client_matched)
        return client_matched

    server_matched = source_item.get("matched_object")
    client_matched = selection.get("matched_object") or server_matched
    if not client_matched:
        if action_key == "add_to_project_notes":
            if FirefliesContextMatchingService.resolve_project(injection, None):
                return None
        raise ApplyValidationError(
            "matched_object is required for action "
            f"'{action_key}' on item {source_item.get('item_id')}",
        )

    client_key = _object_key(client_matched)
    if not client_key:
        raise ApplyValidationError("matched_object is incomplete")

    notes_project_picker = _is_notes_project_picker(action_key, client_key)

    if not notes_project_picker:
        candidate_keys = _candidate_keys(source_item)
        server_key = _object_key(server_matched)

        if candidate_keys:
            if client_key not in candidate_keys:
                raise ApplyValidationError(
                    "matched_object is not among server match_candidates for this item",
                )
        elif server_key and client_key != server_key:
            raise ApplyValidationError(
                "matched_object does not match the server-assigned match for this item",
            )

    if notes_project_picker and not Project.objects.filter(pk=client_key[2]).exists():
        raise ApplyValidationError(
            f"matched_object project {client_key[2]} does not exist",
        )

    _validate_matched_object_scope(injection, source_item, client_matched)
    return client_matched


def _validate_matched_object_scope(injection, item: dict, matched_object: dict) -> None:
    expected_profiles = _expected_client_profile_ids(injection, item)
    if not expected_profiles:
        return

    obj_client = FirefliesContextMatchingService._client_from_matched_object(
        matched_object,
    )
    if not obj_client or not obj_client.get("client_profile_id"):
        return

    profile_id = int(obj_client["client_profile_id"])
    if profile_id not in expected_profiles:
        raise ApplyValidationError(
            "matched_object client is outside the injection scope for this item",
        )
