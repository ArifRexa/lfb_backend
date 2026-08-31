"""
Orchestrates Fireflies context injection pipeline: extract → match → propose actions.
"""

from __future__ import annotations

import logging

from ai_agents.services.fireflies_context_actions import FirefliesContextActionProposalService
from ai_agents.services.fireflies_context_extraction import FirefliesContextExtractionService
from ai_agents.services.fireflies_context_matching import FirefliesContextMatchingService
from integration.models import FirefliesContextInjection

logger = logging.getLogger(__name__)


class FirefliesContextPipelineService:
    """Run full Phase 2 processing for one injection."""

    @classmethod
    def process_injection(cls, injection_id: int) -> dict:
        try:
            injection = FirefliesContextInjection.objects.select_related(
                "meeting",
                "content_type",
            ).get(pk=injection_id)
        except FirefliesContextInjection.DoesNotExist:
            return {"status": "error", "error": "injection_not_found"}

        extract_result = FirefliesContextExtractionService.extract_for_injection(injection_id)
        if extract_result.get("status") != "success":
            return extract_result

        injection.refresh_from_db()
        match_count = FirefliesContextMatchingService.enrich_injection_items(injection)
        injection.refresh_from_db()
        action_count = FirefliesContextActionProposalService.enrich_proposed_actions(
            injection,
        )

        return {
            "status": "success",
            "injection_id": injection_id,
            "item_count": match_count,
            "actions_enriched": action_count,
        }
