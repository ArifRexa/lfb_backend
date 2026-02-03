"""
Human-in-the-Loop (HITL) Module

Provides approval workflow for sensitive operations.
"""

from .config import HITL_CONFIG, requires_approval
from .manager import HITLManager, PendingApproval

__all__ = [
    "HITL_CONFIG",
    "requires_approval",
    "HITLManager",
    "PendingApproval",
]
