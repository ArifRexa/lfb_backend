"""
Workflow-Level Concurrency Lock — prevents conflicting workflows on the same entity.

Uses Django cache (Redis) for lightweight mutex. Locks are acquired at workflow
start and released on completion, error, or abandonment.
"""

import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

# Lock key format: bravo:lock:{workflow_type}:{entity_id}
_LOCK_PREFIX = "bravo:lock"
_DEFAULT_TTL = 300  # 5 minutes


def _lock_key(workflow_type: str, entity_id: int | str) -> str:
    return f"{_LOCK_PREFIX}:{workflow_type}:{entity_id}"


def acquire_workflow_lock(
    workflow_type: str,
    entity_id: int | str,
    user_id: int | str,
    ttl: int = _DEFAULT_TTL,
) -> bool:
    """
    Acquire a workflow lock for the given entity.

    Returns True if acquired, False if already held by another user.
    If the same user already holds the lock, it is renewed.
    """
    key = _lock_key(workflow_type, entity_id)
    existing = cache.get(key)

    if existing is not None:
        if existing.get("user_id") == user_id:
            # Same user — renew the lock
            cache.set(key, {"user_id": user_id}, timeout=ttl)
            return True
        else:
            logger.info(
                "Lock conflict: %s entity %s is locked by user %s (requested by %s)",
                workflow_type,
                entity_id,
                existing.get("user_id"),
                user_id,
            )
            return False

    # No existing lock — acquire
    added = cache.add(key, {"user_id": user_id}, timeout=ttl)
    if added:
        logger.debug("Lock acquired: %s entity %s by user %s", workflow_type, entity_id, user_id)
    return added


def release_workflow_lock(workflow_type: str, entity_id: int | str) -> bool:
    """Release a workflow lock."""
    key = _lock_key(workflow_type, entity_id)
    deleted = cache.delete(key)
    if deleted:
        logger.debug("Lock released: %s entity %s", workflow_type, entity_id)
    return bool(deleted)


def is_locked(workflow_type: str, entity_id: int | str) -> dict | None:
    """
    Check if an entity is locked.

    Returns the lock info dict (with user_id) if locked, None otherwise.
    """
    key = _lock_key(workflow_type, entity_id)
    return cache.get(key)


class WorkflowLockError(Exception):
    """Raised when a workflow lock cannot be acquired."""

    def __init__(self, workflow_type: str, entity_id: int | str, held_by_user_id: int | str):
        self.workflow_type = workflow_type
        self.entity_id = entity_id
        self.held_by_user_id = held_by_user_id
        super().__init__(
            f"This {workflow_type.replace('_', ' ')} is currently being edited "
            f"by another user. Please try again later."
        )
