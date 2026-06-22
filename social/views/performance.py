"""
apps/social/views_performance.py

Performance dashboard + cross-client analytics API views (internal/staff).
"""
from datetime import timedelta
from django.db.models import Avg, Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import ContentItem, PerformanceMetric, PerformanceReport


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def client_summary(request):
    """
    GET /api/social/performance/summary/?client_id=X
    Single-client summary: 4 metric cards + Bravo narrative + top posts.
    """
    client_id = request.query_params.get('client_id')
    if not client_id:
        return Response({'error': 'client_id required'}, status=400)
    
    range_str = request.query_params.get('range', 'month')  # 7d | 30d | month | 90d
    end = timezone.now().date()
    
    if range_str == '7d':
        start = end - timedelta(days=7)
    elif range_str == '30d':
        start = end - timedelta(days=30)
    elif range_str == '90d':
        start = end - timedelta(days=90)
    else:  # month
        start = end.replace(day=1)
    
    prior_start = start - (end - start)
    
    # Aggregate metrics for current period
    items_qs = ContentItem.objects.filter(
        client_id=client_id,
        status='deployed',
        deployed_at__date__gte=start,
        deployed_at__date__lte=end,
    )
    metrics_qs = PerformanceMetric.objects.filter(content_item__in=items_qs)
    current = metrics_qs.aggregate(
        reach=Sum('reach'),
        engagement_rate=Avg('engagement_rate'),
        saves=Sum('saves'),
    )
    
    # Prior period for delta
    prior_items = ContentItem.objects.filter(
        client_id=client_id,
        status='deployed',
        deployed_at__date__gte=prior_start,
        deployed_at__date__lt=start,
    )
    prior_metrics = PerformanceMetric.objects.filter(content_item__in=prior_items)
    prior = prior_metrics.aggregate(
        reach=Sum('reach'),
        engagement_rate=Avg('engagement_rate'),
        saves=Sum('saves'),
    )
    
    # Top 3 posts ranked by reach * engagement_rate
    top_metrics = (
        metrics_qs
        .values('content_item__id', 'content_item__title', 'content_item__platform',
                'content_item__deployed_at')
        .annotate(
            total_reach=Sum('reach'),
            total_engagement=Sum('engagement_count'),
            avg_engagement_rate=Avg('engagement_rate'),
            total_saves=Sum('saves'),
        )
        .order_by('-total_reach')[:3]
    )
    
    # Narrative from cached PerformanceReport
    report = (
        PerformanceReport.objects.filter(
            client_id=client_id, period_type='weekly',
        )
        .order_by('-period_end').first()
    )
    
    return Response({
        'range': range_str,
        'period_start': start,
        'period_end': end,
        'metrics': {
            'reach': current.get('reach') or 0,
            'reach_delta': _delta_pct(current.get('reach'), prior.get('reach')),
            'engagement_rate': float(current.get('engagement_rate') or 0),
            'engagement_rate_delta_pp': _delta_pp(
                current.get('engagement_rate'), prior.get('engagement_rate')
            ),
            'saves': current.get('saves') or 0,
            'saves_delta': _delta_pct(current.get('saves'), prior.get('saves')),
        },
        'narrative': report.narrative if report else 'Narrative will appear after weekly generation runs.',
        'top_posts': list(top_metrics),
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def portfolio_summary(request):
    """
    GET /api/social/performance/portfolio/
    Cross-client view for S9 (Michael's strategy surface).
    """
    end = timezone.now().date()
    start = end.replace(day=1)
    prior_start = (start - timedelta(days=1)).replace(day=1)
    
    from user.models import ClientUser
    
    rows = []
    for client in ClientUser.objects.filter(has_social_contract=True):
        items = ContentItem.objects.filter(
            client=client, status='deployed',
            deployed_at__date__gte=start, deployed_at__date__lte=end,
        )
        metrics = PerformanceMetric.objects.filter(content_item__in=items)
        agg = metrics.aggregate(
            reach=Sum('reach'),
            engagement_rate=Avg('engagement_rate'),
        )
        
        prior_items = ContentItem.objects.filter(
            client=client, status='deployed',
            deployed_at__date__gte=prior_start, deployed_at__date__lt=start,
        )
        prior_agg = PerformanceMetric.objects.filter(
            content_item__in=prior_items
        ).aggregate(reach=Sum('reach'))
        
        reach_delta = _delta_pct(agg.get('reach'), prior_agg.get('reach'))
        
        # Top format for this client
        top_format = (
            items.values('platform').annotate(c=Sum('metrics__reach'))
            .order_by('-c').first()
        )
        
        # Status rules
        if reach_delta >= 5:
            client_status = 'on_track'
        elif reach_delta < -5 or reach_delta == 0:
            client_status = 'needs_review'
        else:
            client_status = 'ramping_up'
        
        rows.append({
            'client_id': client.id,
            'client_name': client.name,
            'posts': items.count(),
            'reach': agg.get('reach') or 0,
            'engagement_rate': float(agg.get('engagement_rate') or 0),
            'reach_delta_pct': reach_delta,
            'top_format': top_format['platform'] if top_format else None,
            'status': client_status,
        })
    
    # Latest strategic insights
    insights = (
        PerformanceReport.objects.filter(period_type='monthly')
        .order_by('-period_end').first()
    )
    
    return Response({
        'period_start': start,
        'period_end': end,
        'clients': rows,
        'strategic_insights': insights.strategic_insights if insights else '',
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def ads_performance(request):
    """
    GET /api/v1/social/performance/ads/?client_id=X

    Reads stored ads performance from AdsPerformanceMetric (populated by Celery
    every 30 minutes). Does not call the Meta API.

    Without ad_account_id: lists ad accounts with stored snapshots.
    With ad_account_id: returns the latest stored insights for that account.

    Query params:
      client_id (required)
      ad_account_id — Meta ad account id (act_123 or 123)
      range — 7d | 30d | 90d | month (default 30d; used for period lookup)
      level — account (default; only account-level data is stored)
      platform — facebook | instagram (optional)
    """
    from ..services.meta_ads_metrics import (
        MetaAdsMetricsError,
        ads_metric_to_response,
        latest_stored_ads_metric,
        list_stored_ad_accounts,
        resolve_period,
    )

    client_id = request.query_params.get("client_id")
    if not client_id:
        return Response({"error": "client_id required"}, status=status.HTTP_400_BAD_REQUEST)

    try:
        client_id_int = int(client_id)
    except ValueError:
        return Response({"error": "client_id must be an integer"}, status=400)

    ad_account_id = request.query_params.get("ad_account_id")
    range_str = request.query_params.get("range", "30d")
    level = request.query_params.get("level", "account")
    platform = request.query_params.get("platform")

    try:
        if not ad_account_id:
            accounts = list_stored_ad_accounts(client_id=client_id_int)
            if not accounts:
                return Response(
                    {
                        "client_id": client_id_int,
                        "ad_accounts": [],
                        "message": (
                            "No ads performance data stored yet. "
                            "Data is ingested every 30 minutes after Meta is connected."
                        ),
                    }
                )
            return Response(
                {
                    "client_id": client_id_int,
                    "ad_accounts": accounts,
                    "message": "Pass ad_account_id to fetch stored insights.",
                }
            )

        if level != "account":
            return Response(
                {
                    "error": (
                        f"Stored ads data is only available at account level, "
                        f"not {level!r}."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            period_start, period_end = resolve_period(range_str)
        except MetaAdsMetricsError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        stored = latest_stored_ads_metric(
            client_id=client_id_int,
            ad_account_id=ad_account_id,
            period_start=period_start,
            period_end=period_end,
            level=level,
            platform=platform,
        )
        if not stored:
            return Response(
                {
                    "error": (
                        "No stored ads performance for this client/ad account. "
                        "Wait for the next ingest cycle or run "
                        "ingest_ads_performance_metrics manually."
                    ),
                    "client_id": client_id_int,
                    "ad_account_id": ad_account_id,
                    "platform": platform,
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        payload = ads_metric_to_response(stored, range_str=range_str)
        return Response(payload)
    except MetaAdsMetricsError as exc:
        return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)


def _delta_pct(current, prior):
    if not prior:
        return 0
    if not current:
        return -100
    return round(((float(current) - float(prior)) / float(prior)) * 100, 1)


def _delta_pp(current, prior):
    """Percentage-point delta for percentage values."""
    if current is None or prior is None:
        return 0
    return round(float(current) - float(prior), 2)
