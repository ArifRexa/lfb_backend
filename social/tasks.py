"""
apps/social/tasks.py

Celery tasks for the S-workstream.

Wire into Celery beat:

    CELERY_BEAT_SCHEDULE = {
        'social-ingest-metrics-daily': {
            'task': 'social.tasks.ingest_performance_metrics',
            'schedule': crontab(hour=6, minute=0),  # 6 AM CT daily
        },
        'social-weekly-narrative': {
            'task': 'social.tasks.generate_weekly_narratives',
            'schedule': crontab(hour=22, minute=0, day_of_week='sun'),  # Sunday 10 PM
        },
        'social-monthly-insights': {
            'task': 'social.tasks.generate_monthly_insights',
            'schedule': crontab(hour=22, minute=0, day_of_month='1'),  # 1st of month, 10 PM
        },
        'social-monday-ready-check': {
            'task': 'social.tasks.monday_ready_check',
            'schedule': crontab(hour=8, minute=0, day_of_week='mon'),  # Monday 8 AM CT
        },
        'social-shoot-prep-monitor': {
            'task': 'social.tasks.monitor_shoot_prep',
            'schedule': 3600.0,  # hourly
        },
    }
"""
from datetime import datetime, timedelta
from celery import shared_task
from django.utils import timezone


@shared_task
def ingest_performance_metrics():
    """Daily ingestion job. Pulls metrics from IG/FB/TikTok APIs.
    
    For MVP+, this populates PerformanceMetric rows from each platform's
    Graph API equivalents. ADAPT: implement actual API clients per platform.
    """
    from .models import ContentItem, PerformanceMetric
    
    # Pull metrics for deployed ContentItems from last 90 days
    cutoff = timezone.now() - timedelta(days=90)
    items = ContentItem.objects.filter(
        status='deployed',
        deployed_at__gte=cutoff,
        deployed_platform_id__isnull=False,
    ).exclude(deployed_platform_id='')
    
    captured = 0
    for item in items:
        try:
            # ADAPT: call platform-specific API client based on item.platform
            payload = _fetch_platform_metrics(item)
            if not payload:
                continue
            
            PerformanceMetric.objects.create(
                content_item=item,
                captured_at=timezone.now(),
                reach=payload.get('reach', 0),
                impressions=payload.get('impressions', 0),
                engagement_count=payload.get('engagement_count', 0),
                engagement_rate=payload.get('engagement_rate', 0),
                saves=payload.get('saves', 0),
                shares=payload.get('shares', 0),
                comments=payload.get('comments', 0),
                raw_payload=payload,
            )
            captured += 1
        except Exception as exc:
            import logging
            logging.exception(f"Failed to ingest metrics for {item.pk}: {exc}")
    
    return {'captured': captured, 'total': items.count()}


def _fetch_platform_metrics(item):
    """ADAPT: dispatch to the right API client based on item.platform."""
    # Stub — replace with real Graph API calls
    return None


@shared_task
def generate_weekly_narratives():
    """Sunday night: regenerate weekly performance narratives per active social client."""
    from .models import PerformanceReport
    from .bravo_prompts import generate_performance_narrative
    from apps.client.models import Client  # ADAPT
    
    end = timezone.now().date()
    start = end - timedelta(days=6)  # Mon-Sun
    
    for client in Client.objects.filter(has_social_contract=True):
        narrative = generate_performance_narrative(client, start, end)
        
        PerformanceReport.objects.update_or_create(
            client=client,
            period_start=start,
            period_end=end,
            period_type='weekly',
            defaults={'narrative': narrative},
        )


@shared_task
def generate_monthly_insights():
    """First of the month: regenerate cross-portfolio strategic insights."""
    from .models import PerformanceReport
    from .bravo_prompts import generate_strategic_insights
    from apps.client.models import Client  # ADAPT
    
    today = timezone.now().date()
    end = today.replace(day=1) - timedelta(days=1)
    start = end.replace(day=1)
    
    insights = generate_strategic_insights(start, end)
    
    # Store as a single portfolio-level monthly report (any client field, since insights are global)
    first_client = Client.objects.filter(has_social_contract=True).first()
    if first_client:
        PerformanceReport.objects.update_or_create(
            client=first_client,
            period_start=start,
            period_end=end,
            period_type='monthly',
            defaults={
                'narrative': '',
                'strategic_insights': insights,
            },
        )


@shared_task
def monday_ready_check():
    """Monday 8 AM CT: post context dump to social team Slack channel."""
    from .bravo_prompts import generate_ready_check
    from .notifications import notify_slack_social
    
    from apps.client.models import Client  # ADAPT
    
    summary_blocks = []
    for client in Client.objects.filter(has_social_contract=True):
        block = generate_ready_check(client)
        if block:
            summary_blocks.append(block)
    
    full_message = (
        ":wave: *Monday Ready Check*\n\n"
        + "\n\n".join(summary_blocks)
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
        state__in=['scheduled', 'in_prep'],
        date__gte=now.date(),
    )
    
    for shoot in shoots:
        # Compute shoot datetime
        shoot_dt = datetime.combine(shoot.date, shoot.start_time)
        shoot_dt = timezone.make_aware(shoot_dt)
        
        if shoot_dt > cutoff:
            continue  # not in alert window yet
        
        incomplete = shoot.checklist_items.exclude(status='completed').exclude(item_type='manual').count()
        if incomplete > 0:
            notify_slack_social(
                f":warning: Shoot in <48h for {shoot.client.name} ({shoot.date}). "
                f"{incomplete} prep items still pending."
            )
