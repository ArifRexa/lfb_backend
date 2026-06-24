"""
Learning loop service — records badge resolution feedback to improve
routing accuracy and extraction confidence thresholds over time.
"""
import logging

from django.db.models import F, Sum

logger = logging.getLogger(__name__)

DEFAULT_CONFIDENCE_THRESHOLD = 0.7
HIGH_ACCEPTANCE_THRESHOLD = 0.55
LOW_ACCEPTANCE_THRESHOLD = 0.85
MIN_SAMPLES_FOR_ADJUSTMENT = 5
DEACTIVATION_REJECTION_RATE = 0.7
DEACTIVATION_MIN_SAMPLES = 5


class RoutingLearningService:

    @staticmethod
    def record_badge_feedback(badge, accepted: bool):
        if badge.source != "email" or not badge.source_email_id:
            return

        email = badge.source_email
        _update_routing_mapping(email, accepted)
        _update_extraction_feedback(email, accepted)

    @staticmethod
    def get_confidence_threshold(sender_domain: str) -> float:
        from integration.models.extraction_feedback import ExtractionFeedback

        agg = ExtractionFeedback.objects.filter(
            sender_domain=sender_domain,
        ).aggregate(
            total_accepted=Sum("items_accepted"),
            total_rejected=Sum("items_rejected"),
        )

        accepted = agg["total_accepted"] or 0
        rejected = agg["total_rejected"] or 0
        total = accepted + rejected

        if total < MIN_SAMPLES_FOR_ADJUSTMENT:
            return DEFAULT_CONFIDENCE_THRESHOLD

        acceptance_rate = accepted / total

        if acceptance_rate > 0.8:
            return HIGH_ACCEPTANCE_THRESHOLD
        elif acceptance_rate < 0.3:
            return LOW_ACCEPTANCE_THRESHOLD
        return DEFAULT_CONFIDENCE_THRESHOLD

    @staticmethod
    def get_sender_stats(sender_email: str) -> dict:
        from integration.models.gmail import SenderProjectMapping
        from integration.models.extraction_feedback import ExtractionFeedback

        mappings = SenderProjectMapping.objects.filter(sender_email=sender_email.lower())
        mapping_agg = mappings.aggregate(
            total_accepted=Sum("times_accepted"),
            total_rejected=Sum("times_rejected"),
        )

        extraction_agg = ExtractionFeedback.objects.filter(
            sender_email=sender_email.lower(),
        ).aggregate(
            total_accepted=Sum("items_accepted"),
            total_rejected=Sum("items_rejected"),
        )

        return {
            "routing_mappings": mappings.count(),
            "routing_times_accepted": mapping_agg["total_accepted"] or 0,
            "routing_times_rejected": mapping_agg["total_rejected"] or 0,
            "extraction_accepted": extraction_agg["total_accepted"] or 0,
            "extraction_rejected": extraction_agg["total_rejected"] or 0,
        }


def _update_routing_mapping(email, accepted: bool):
    from integration.models.gmail import SenderProjectMapping

    sender = (email.sender_email or "").lower()
    if not sender or not email.project_id:
        return

    try:
        mapping = SenderProjectMapping.objects.get(
            sender_email=sender,
            project=email.project,
        )
    except SenderProjectMapping.DoesNotExist:
        return

    field = "times_accepted" if accepted else "times_rejected"
    SenderProjectMapping.objects.filter(pk=mapping.pk).update(
        **{field: F(field) + 1}
    )

    mapping.refresh_from_db()
    total = mapping.times_accepted + mapping.times_rejected
    if (
        total >= DEACTIVATION_MIN_SAMPLES
        and mapping.times_rejected / total > DEACTIVATION_REJECTION_RATE
    ):
        mapping.is_active = False
        mapping.save(update_fields=["is_active"])
        logger.info(
            "Deactivated mapping %s→%s (rejected %d/%d)",
            sender, email.project, mapping.times_rejected, total,
        )


def _update_extraction_feedback(email, accepted: bool):
    from integration.models.extraction_feedback import ExtractionFeedback
    from ai_agents.models import ActionItemBadge

    sender = (email.sender_email or "").lower()
    domain = sender.split("@")[-1] if "@" in sender else ""

    total_badges = ActionItemBadge.objects.filter(source_email=email).count()

    fb, created = ExtractionFeedback.objects.get_or_create(
        email=email,
        defaults={
            "sender_email": sender,
            "sender_domain": domain,
            "project": email.project,
            "total_items_extracted": total_badges,
        },
    )

    field = "items_accepted" if accepted else "items_rejected"
    update_kwargs = {field: F(field) + 1}
    if not created:
        update_kwargs["total_items_extracted"] = total_badges

    ExtractionFeedback.objects.filter(pk=fb.pk).update(**update_kwargs)
