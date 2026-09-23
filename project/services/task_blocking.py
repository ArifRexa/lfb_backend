"""
Throttle A7 — infer whether a blocked task frees assignee capacity (swimlane utilisation).
"""

from __future__ import annotations

EXTERNAL_WAIT_KEYWORDS = (
    "vendor",
    "client",
    "customer",
    "shipping",
    "freight",
    "approval",
    "sign-off",
    "sign off",
)

INTERNAL_WAIT_KEYWORDS = (
    "teammate",
    "team member",
    "coworker",
    "colleague",
    "file",
    "dependency",
    "waiting on internal",
    "blocked by dev",
)


def infer_block_frees_capacity(blocking_reason: str) -> bool:
    """
    Classify blocking reason text.

    External waits → True (frees capacity). Internal waits → False.
    Unknown/empty → False (conservative: still counts toward utilisation).
    """
    text = (blocking_reason or "").lower()
    if not text.strip():
        return False

    for keyword in EXTERNAL_WAIT_KEYWORDS:
        if keyword in text:
            return True

    for keyword in INTERNAL_WAIT_KEYWORDS:
        if keyword in text:
            return False

    return False
