from __future__ import annotations

from django.conf import settings


def get_public_action_urls(public_token) -> dict[str, str]:
    base = getattr(
        settings,
        "PROPOSAL_PUBLIC_API_BASE_URL",
        "http://localhost:8000",
    ).rstrip("/")
    token = str(public_token)
    prefix = f"{base}/api/public/proposals/{token}"
    return {
        "approve_url": f"{prefix}/approve/",
        "reject_url": f"{prefix}/reject/",
        "revision_url": f"{prefix}/revision/",
    }
