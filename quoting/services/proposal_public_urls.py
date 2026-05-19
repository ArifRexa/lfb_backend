from __future__ import annotations

from django.conf import settings


def get_public_proposal_url(public_token) -> str:
    base = getattr(
        settings,
        "PROPOSAL_PUBLIC_API_BASE_URL",
        "http://localhost:8000",
    ).rstrip("/")
    token = str(public_token)
    return f"{base}/api/public/proposals/{token}/"


def get_public_action_urls(public_token) -> dict[str, str]:
    proposal_url = get_public_proposal_url(public_token)
    return {
        "proposal_url": proposal_url,
        "approve_url": f"{proposal_url}?action=approve",
        "reject_url": f"{proposal_url}?action=reject",
        "revision_url": f"{proposal_url}?action=revision",
    }
