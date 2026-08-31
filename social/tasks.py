"""Celery tasks for the S-workstream.

Wire into Celery beat (extend CELERY_BEAT_SCHEDULE in app/settings.py):

    "social-ingest-metrics-daily": {
        "task": "social.tasks.ingest_performance_metrics",
        "schedule": crontab(hour=6, minute=0),
    },
    "social-publish-due-content": {
        "task": "social.tasks.publish_due_content_items",
        "schedule": crontab(minute="*/5"),
    },
    "social-weekly-narrative": {
        "task": "social.tasks.generate_weekly_narratives",
        "schedule": crontab(hour=22, minute=0, day_of_week="sun"),
    },
    "social-monthly-insights": {
        "task": "social.tasks.generate_monthly_insights",
        "schedule": crontab(hour=22, minute=0, day_of_month="1"),
    },
    "social-monday-ready-check": {
        "task": "social.tasks.monday_ready_check",
        "schedule": crontab(hour=8, minute=0, day_of_week="mon"),
    },
    "social-shoot-prep-monitor": {
        "task": "social.tasks.monitor_shoot_prep",
        "schedule": 3600.0,
    },
    "social-ingest-ads-metrics": {
        "task": "social.tasks.ingest_ads_performance_metrics",
        "schedule": crontab(minute="*/30"),
    },
"""

from datetime import datetime, timedelta
from celery import shared_task
from django.utils import timezone

from ai_agents.observability.celery_trace import trace_celery_llm_task


# ============================================================================
# Publishing
# ============================================================================


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
)
def publish_content_item(self, content_item_id: int):
    """Publish one ContentItem to its target platform.

    Resolves the right ClientSocialAccount → page/account, calls the
    platform publishing service, persists `deployed_*` fields, and
    transitions to 'deployed' (which fires the existing side effects).
    """
    from .constants import PLATFORM_TO_PROVIDER, PlatformChoices, SocialProviderChoices
    from .models import ClientSocialAccount, ContentItem
    from .status_machines import InvalidTransition, transition_content_item

    item = ContentItem.objects.select_related("client", "concept").get(
        pk=content_item_id
    )

    if item.status == "deployed":
        return {"skipped": True, "reason": "already deployed"}

    provider = PLATFORM_TO_PROVIDER.get(item.platform)
    if not provider:
        raise ValueError(
            f"ContentItem {item.pk} platform {item.platform!r} is unknown."
        )

    link = (
        ClientSocialAccount.objects.select_related(
            "meta_page", "meta_page__account", "tiktok_account"
        )
        .filter(
            client=item.client,
            provider=provider,
            is_default=True,
            is_active=True,
        )
        .first()
    )
    if not link:
        raise RuntimeError(
            f"No active ClientSocialAccount link for client={item.client_id} "
            f"provider={provider}. Connect the account from the portal first."
        )

    media_urls, caption = _resolve_media_and_caption(item)

    if provider in (
        SocialProviderChoices.FACEBOOK,
        SocialProviderChoices.INSTAGRAM,
    ):
        from .services.meta_publishing import MetaPublishingService

        result = MetaPublishingService(link.meta_page).publish(
            platform=item.platform,
            media_urls=media_urls,
            caption=caption,
        )
    elif provider == SocialProviderChoices.TIKTOK:
        from .services.tiktok_publishing import TikTokPublishingService

        result = TikTokPublishingService(link.tiktok_account).publish_video(
            video_url=media_urls[0],
            caption=caption,
        )
    else:
        raise ValueError(f"Provider {provider} has no publisher.")

    try:
        transition_content_item(
            item,
            "deployed",
            deployed_asset_url=result.get("permalink_url", ""),
            deployed_platform_id=result.get("platform_id", ""),
        )
    except InvalidTransition:
        # Already in a non-deployable state (deployed/etc); just persist URLs.
        item.deployed_asset_url = result.get("permalink_url", "")
        item.deployed_platform_id = result.get("platform_id", "")
        item.save(
            update_fields=["deployed_asset_url", "deployed_platform_id", "updated_at"]
        )

    return {
        "content_item_id": item.pk,
        "platform_id": result.get("platform_id"),
        "permalink_url": result.get("permalink_url"),
    }


@shared_task
def publish_due_content_items():
    """Find ContentItems whose scheduled_at has passed and publish them."""
    from .models import ContentItem

    now = timezone.now()
    qs = ContentItem.objects.filter(
        status__in=["scheduled", "ready_to_deploy"],
        scheduled_at__lte=now,
    ).values_list("pk", flat=True)

    dispatched = 0
    for pk in qs:
        publish_content_item.delay(pk)
        dispatched += 1
    return {"dispatched": dispatched}


def _resolve_media_and_caption(item):
    """Pick the best (urls, caption) tuple for the publish call.

    Preference order for the source URL:
      1. item.deliverable_asset_url  (Mariel's static design output)
      2. item.concept.final_asset.file.url  (shot deliverable)
      3. item.concept.preview_asset.file.url  (fallback for previews)
    """
    media_urls = []
    if item.deliverable_asset_url:
        media_urls.append(item.deliverable_asset_url)
    else:
        for attr in ("final_asset", "preview_asset"):
            asset = getattr(item.concept, attr, None)
            if asset and getattr(asset, "file", None):
                try:
                    media_urls.append(asset.file.url)
                    break
                except Exception:
                    continue

    if not media_urls:
        raise RuntimeError(
            f"ContentItem {item.pk}: no resolvable media URL to publish."
        )

    caption = (
        item.concept.description
        or item.concept.direction
        or item.title
        or ""
    )
    return media_urls, caption


# ============================================================================
# Metrics
# ============================================================================


@shared_task
def ingest_performance_metrics():
    """Daily ingestion. Pulls per-item metrics from IG/FB/TikTok APIs."""
    from .models import ContentItem, PerformanceMetric

    cutoff = timezone.now() - timedelta(days=90)
    items = ContentItem.objects.filter(
        status="deployed",
        deployed_at__gte=cutoff,
        deployed_platform_id__isnull=False,
    ).exclude(deployed_platform_id="")

    captured = 0
    failed = 0
    for item in items:
        try:
            payload = _fetch_platform_metrics(item)
            if not payload:
                continue
            PerformanceMetric.objects.create(
                content_item=item,
                captured_at=timezone.now(),
                reach=payload.get("reach", 0),
                impressions=payload.get("impressions", 0),
                engagement_count=payload.get("engagement_count", 0),
                engagement_rate=payload.get("engagement_rate", 0),
                saves=payload.get("saves", 0),
                shares=payload.get("shares", 0),
                comments=payload.get("comments", 0),
                raw_payload=payload.get("raw_payload", {}),
            )
            captured += 1
        except Exception as exc:
            failed += 1
            import logging

            logging.getLogger(__name__).exception(
                "Failed to ingest metrics for ContentItem %s: %s", item.pk, exc
            )

    return {"captured": captured, "failed": failed, "total": items.count()}


@shared_task
def ingest_ads_performance_metrics():
    """Every 30 minutes: pull Meta ads insights into AdsPerformanceMetric."""
    import logging

    from .models import MetaAccount
    from .services.meta_ads_metrics import (
        MetaAdsMetricsError,
        ingest_client_ads_metrics,
    )

    log = logging.getLogger(__name__)
    client_ids = (
        MetaAccount.objects.filter(is_active=True)
        .values_list("client_id", flat=True)
        .distinct()
    )

    totals = {"clients": 0, "captured": 0, "failed": 0, "skipped": 0}
    for client_id in client_ids:
        try:
            result = ingest_client_ads_metrics(client_id=client_id)
        except MetaAdsMetricsError as exc:
            totals["skipped"] += 1
            log.warning("Skipping ads ingest for client %s: %s", client_id, exc)
            continue

        totals["clients"] += 1
        totals["captured"] += result.get("captured", 0)
        totals["failed"] += result.get("failed", 0)

    return totals


def _fetch_platform_metrics(item):
    """Dispatch to the right platform metrics service based on item.platform."""
    from .constants import PLATFORM_TO_PROVIDER, SocialProviderChoices

    provider = PLATFORM_TO_PROVIDER.get(item.platform)
    if provider in (
        SocialProviderChoices.FACEBOOK,
        SocialProviderChoices.INSTAGRAM,
    ):
        from .services.meta_metrics import fetch_for_item as meta_fetch

        return meta_fetch(item)
    if provider == SocialProviderChoices.TIKTOK:
        from .services.tiktok_metrics import fetch_for_item as tiktok_fetch

        return tiktok_fetch(item)
    return None


# ============================================================================
# Narratives + ready checks (unchanged from earlier scaffold)
# ============================================================================


@shared_task
@trace_celery_llm_task("celery_weekly_narratives", "social_bravo")
def generate_weekly_narratives():
    """Sunday night: regenerate weekly performance narratives per active social client."""
    from .bravo_prompts import generate_performance_narrative
    from .models import PerformanceReport
    from user.models import ClientUser

    end = timezone.now().date()
    start = end - timedelta(days=6)

    for client in ClientUser.objects.filter(has_social_contract=True):
        narrative = generate_performance_narrative(client, start, end)
        PerformanceReport.objects.update_or_create(
            client=client,
            period_start=start,
            period_end=end,
            period_type="weekly",
            defaults={"narrative": narrative},
        )


@shared_task
@trace_celery_llm_task("celery_monthly_insights", "social_bravo")
def generate_monthly_insights():
    """First of the month: regenerate cross-portfolio strategic insights."""
    from .bravo_prompts import generate_strategic_insights
    from .models import PerformanceReport
    from user.models import ClientUser

    today = timezone.now().date()
    end = today.replace(day=1) - timedelta(days=1)
    start = end.replace(day=1)

    insights = generate_strategic_insights(start, end)

    first_client = ClientUser.objects.filter(has_social_contract=True).first()
    if first_client:
        PerformanceReport.objects.update_or_create(
            client=first_client,
            period_start=start,
            period_end=end,
            period_type="monthly",
            defaults={"narrative": "", "strategic_insights": insights},
        )


@shared_task
@trace_celery_llm_task("celery_monday_ready_check", "social_bravo")
def monday_ready_check():
    """Monday 8 AM CT: post context dump to social team Slack channel."""
    from .bravo_prompts import generate_ready_check
    from .notifications import notify_slack_social
    from user.models import ClientUser

    summary_blocks = []
    for client in ClientUser.objects.filter(has_social_contract=True):
        block = generate_ready_check(client)
        if block:
            summary_blocks.append(block)

    full_message = (
        ":wave: *Monday Ready Check*\n\n" + "\n\n".join(summary_blocks)
    )
    notify_slack_social(full_message)


@shared_task
def monitor_shoot_prep():
    """Hourly: check upcoming shoots, flag prep-incomplete ones."""
    from .models import Shoot
    from .notifications import notify_slack_social

    now = timezone.now()
    cutoff = now + timedelta(hours=48)

    shoots = Shoot.objects.filter(
        status__in=["scheduled", "in_prep"],
        date__gte=now.date(),
    )

    for shoot in shoots:
        shoot_dt = datetime.combine(shoot.date, shoot.start_time)
        shoot_dt = timezone.make_aware(shoot_dt)
        if shoot_dt > cutoff:
            continue
        incomplete = (
            shoot.checklist_items.exclude(status="completed")
            .exclude(item_type="manual")
            .count()
        )
        if incomplete > 0:
            notify_slack_social(
                f":warning: Shoot in <48h for {shoot.client.name} ({shoot.date}). "
                f"{incomplete} prep items still pending."
            )
