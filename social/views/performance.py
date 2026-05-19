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
    
    from apps.client.models import Client  # ADAPT import
    
    rows = []
    for client in Client.objects.filter(has_social_contract=True):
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


def _delta_pct(current, prior):
    if not prior:
        return 0
    if not current:
        return -100
    return round(((current - prior) / prior) * 100, 1)


def _delta_pp(current, prior):
    """Percentage-point delta for percentage values."""
    if current is None or prior is None:
        return 0
    return round(float(current) - float(prior), 2)
