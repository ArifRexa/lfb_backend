"""
apps/social/bravo_prompts.py

Bravo prompt templates and helper functions for the 4 social behaviors:
- Monday Ready Check (weekly team context dump)
- Idea generation (S6 "Generate ideas")
- Performance narrative (S4 dashboard weekly)
- Strategic insights (S9 cross-client monthly)

Owned by Sabbir. Pressure-test his comprehension before he starts building
(see BUILD_GUIDE.md §4 for the comprehension test pattern).
"""
import json
from datetime import timedelta
from django.utils import timezone


# === Monday Ready Check ===

READY_CHECK_PROMPT = """
You're generating a Monday Ready Check summary for the LFB social team for client {client_name}.

Data from the past 7 days:
- Posts deployed: {recent_posts}
- Performance summary: {performance_summary}
- Outstanding client decisions: {pending_decisions}
- Upcoming this week: {upcoming_content}
- Anything flagged: {flags}

Generate a single paragraph (4-6 sentences) summarizing what the team should know walking into the week.

Rules:
- Be specific. Use actual post titles and numbers.
- Lead with positives, end with anything needing attention.
- LFB voice: warm, direct, no jargon.
- Don't repeat data from the structured summary above - synthesize.

Output as plain text (no JSON).
"""


def generate_ready_check(client) -> str:
    """Generate the Monday Ready Check block for a single client."""
    from .models import ContentItem, Concept, DateChangeRequest
    
    now = timezone.now()
    week_ago = now - timedelta(days=7)
    
    recent_posts = list(ContentItem.objects.filter(
        client=client, status='deployed', deployed_at__gte=week_ago,
    ).values_list('title', flat=True))
    
    pending_concepts = Concept.objects.filter(
        client=client, status='sent',
    ).count()
    
    pending_dcrs = DateChangeRequest.objects.filter(
        content_item__client=client, status='pending',
    ).count()
    
    upcoming = list(ContentItem.objects.filter(
        client=client, scheduled_at__gte=now,
        scheduled_at__lte=now + timedelta(days=7),
    ).values_list('title', flat=True))
    
    # ADAPT: call Bravo (Claude API) with this prompt
    payload = {
        'client_name': client.name,
        'recent_posts': recent_posts,
        'performance_summary': _summarize_performance(client, week_ago, now),
        'pending_decisions': f"{pending_concepts} concepts awaiting picks, {pending_dcrs} date change requests",
        'upcoming_content': upcoming,
        'flags': [],  # ADAPT: hook in any team-flagged items
    }
    
    prompt = READY_CHECK_PROMPT.format(**payload)
    return _call_bravo(prompt)


# === Idea generation ===

IDEA_GENERATION_PROMPT = """
You're generating raw social media concept ideas for {client_name}.

Context:
- Recent campaigns: {recent_concepts}
- Last 30 days performance summary: {performance_summary}
- Last week's structure (formats deployed): {last_week_formats}
- Client's tone: {client_tone}
- Client's brand pillars: {brand_pillars}

Generate {count} raw ideas. For each:
- Title (short, evocative)
- 1-2 sentence description
- Best platform format (reel | carousel | story | static_grid | tiktok)
- Why this would land for this audience right now (1 sentence)

Rules:
- NEVER repeat a concept already in the library
- NEVER reuse exact phrasing from prior concepts
- NEVER suggest pricing or commercial terms
- LFB voice: warm, specific, no jargon

Output as JSON: [{{"title": "...", "description": "...", "format": "reel", "rationale": "..."}}, ...]
"""


def generate_ideas(client, count: int = 5) -> list:
    """Generate raw concept ideas for a client."""
    from .models import Concept
    
    recent_concepts = list(Concept.objects.filter(
        client=client,
    ).order_by('-created_at')[:20].values_list('title', flat=True))
    
    library_concepts = list(Concept.objects.filter(
        client=client, state__in=['rejected', 'deferred', 'archived'],
    ).values_list('title', flat=True))
    
    prompt = IDEA_GENERATION_PROMPT.format(
        client_name=client.name,
        recent_concepts=recent_concepts + library_concepts,
        performance_summary=_summarize_performance(
            client, timezone.now() - timedelta(days=30), timezone.now(),
        ),
        last_week_formats=_last_week_formats(client),
        client_tone=getattr(client, 'communication_style', 'professional, warm'),
        brand_pillars=getattr(client, 'brand_pillars', []),
        count=count,
    )
    
    raw = _call_bravo(prompt)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Fallback: return empty list, log
        import logging
        logging.error(f"Bravo idea generation returned non-JSON: {raw[:200]}")
        return []


# === Performance narrative (weekly) ===

NARRATIVE_PROMPT = """
Write a friendly performance summary for this client's social media dashboard.
Period: {period_start} to {period_end}.

Data:
- Client: {client_name}
- Posts this period: {posts_count}
- Top 5 posts by engagement: {top_posts}
- Trend vs prior period: {deltas}
- Format breakdown: {format_breakdown}

Rules:
- Write for the client reading their own dashboard — "your posts", "your audience".
- Lead with what worked and why it mattered. Save concerns for the end.
- Be specific. Reference actual post titles and real numbers.
- 4-6 sentences max.
- NEVER use: synergy, leverage, best-in-class, partner-driven, world-class.
- NEVER mention internal tools, team names, or how the summary was generated.
- LFB voice: warm, specific, no jargon.

Output as plain text (no JSON).
"""


def generate_performance_narrative(client, period_start, period_end) -> str:
    """Generate the weekly performance narrative for S4 dashboard."""
    from .models import ContentItem, PerformanceMetric
    from django.db.models import Sum, Avg
    
    items = ContentItem.objects.filter(
        client=client, status='deployed',
        deployed_at__date__gte=period_start,
        deployed_at__date__lte=period_end,
    )
    
    top_metrics = (
        PerformanceMetric.objects.filter(content_item__in=items)
        .values('content_item__title')
        .annotate(total_engagement=Sum('engagement_count'), avg_rate=Avg('engagement_rate'))
        .order_by('-total_engagement')[:5]
    )
    
    prompt = NARRATIVE_PROMPT.format(
        client_name=client.name,
        period_start=period_start,
        period_end=period_end,
        posts_count=items.count(),
        top_posts=list(top_metrics),
        deltas=_compute_deltas(client, period_start, period_end),
        format_breakdown=_format_breakdown(items),
    )
    
    return _call_bravo(prompt)


# === Strategic insights (monthly) ===

STRATEGIC_INSIGHTS_PROMPT = """
You're advising LFB's strategy lead (Michael) on social performance across the portfolio for the period {period_start} to {period_end}.

Data (all clients):
- Per-client deltas: {client_deltas}
- Format performance by client: {format_breakdown}
- Cross-client patterns: {cross_client_signals}

Generate 3-5 strategic insights. Focus on:
- Patterns suggesting portfolio-level decisions
- Underperforming clients needing intervention
- Format trends shaping future content mix
- ROI signals (which clients convert effort to results)

Rules:
- Be specific. Use actual numbers.
- Don't hedge. Make recommendations.
- LFB voice: direct, no jargon.
- Flag ReadyCo prominently if its performance is declining (even though it's lowest priority — Michael wants to know).

Output as plain text (no JSON).
"""


def generate_strategic_insights(period_start, period_end) -> str:
    """Generate cross-client strategic insights for S9."""
    from apps.client.models import Client  # ADAPT
    
    client_deltas = {}
    for client in Client.objects.filter(has_social_contract=True):
        client_deltas[client.name] = _compute_deltas(client, period_start, period_end)
    
    prompt = STRATEGIC_INSIGHTS_PROMPT.format(
        period_start=period_start,
        period_end=period_end,
        client_deltas=client_deltas,
        format_breakdown={},  # ADAPT: compute cross-client format performance
        cross_client_signals={},  # ADAPT: compute portfolio patterns
    )
    
    return _call_bravo(prompt)


# === Helpers ===

def _call_bravo(prompt: str) -> str:
    """Call the shared Bravo LLM stack for social narrative generation.

    Previously this was a stub (`apps.bravo.client.call_claude`) that always
    returned '' on ImportError — which left S4 dashboard narratives empty.
    Wire to `ai_agents.agents.base.get_llm` so client-facing narratives are
    produced by the same model family as chat Bravo.
    """
    try:
        from ai_agents.agents.base import get_llm
        from ai_agents.observability.invoke import invoke_with_trace
        from ai_agents.utils.llm_content import coerce_to_text

        llm = get_llm(fast=True, temperature=0.4, max_tokens=800)
        resp = invoke_with_trace(llm, prompt, operation_name="social_bravo", agent_name="social_bravo", phase="llm", fast=True)
        text = coerce_to_text(resp.content if hasattr(resp, "content") else resp)
        return (text or "").strip()
    except Exception:
        try:
            from apps.bravo.client import call_claude

            return call_claude(prompt) or ""
        except ImportError:
            return ""


def _summarize_performance(client, start, end) -> dict:
    """Compute a compact performance summary dict."""
    from .models import ContentItem, PerformanceMetric
    from django.db.models import Sum, Avg
    
    items = ContentItem.objects.filter(
        client=client, status='deployed',
        deployed_at__date__gte=start.date() if hasattr(start, 'date') else start,
        deployed_at__date__lte=end.date() if hasattr(end, 'date') else end,
    )
    
    metrics = PerformanceMetric.objects.filter(content_item__in=items).aggregate(
        reach=Sum('reach'),
        engagement_rate=Avg('engagement_rate'),
    )
    
    return {
        'posts_deployed': items.count(),
        'total_reach': metrics.get('reach') or 0,
        'avg_engagement_rate': float(metrics.get('engagement_rate') or 0),
    }


def _last_week_formats(client) -> dict:
    from .models import ContentItem
    week_ago = timezone.now() - timedelta(days=7)
    items = ContentItem.objects.filter(
        client=client, deployed_at__gte=week_ago,
    )
    return dict(items.values_list('platform').annotate(c=__import__('django.db.models').db.models.Count('id')))


def _compute_deltas(client, period_start, period_end) -> dict:
    """Compute deltas vs prior period for this client."""
    from .models import ContentItem, PerformanceMetric
    from django.db.models import Sum, Avg
    
    period_len = (period_end - period_start).days or 1
    prior_start = period_start - timedelta(days=period_len)
    prior_end = period_start - timedelta(days=1)
    
    def get_agg(start, end):
        items = ContentItem.objects.filter(
            client=client, status='deployed',
            deployed_at__date__gte=start, deployed_at__date__lte=end,
        )
        return PerformanceMetric.objects.filter(content_item__in=items).aggregate(
            reach=Sum('reach'),
            engagement_rate=Avg('engagement_rate'),
        )
    
    current = get_agg(period_start, period_end)
    prior = get_agg(prior_start, prior_end)
    
    return {
        'reach_delta': _pct_delta(current.get('reach'), prior.get('reach')),
        'engagement_delta_pp': _pp_delta(current.get('engagement_rate'), prior.get('engagement_rate')),
    }


def _format_breakdown(items_qs) -> dict:
    """Aggregate engagement by platform across this period's items."""
    from .models import PerformanceMetric
    from django.db.models import Avg, Sum
    
    breakdown = {}
    for platform in items_qs.values_list('platform', flat=True).distinct():
        platform_items = items_qs.filter(platform=platform)
        agg = PerformanceMetric.objects.filter(content_item__in=platform_items).aggregate(
            reach=Sum('reach'),
            engagement_rate=Avg('engagement_rate'),
        )
        breakdown[platform] = {
            'reach': agg.get('reach') or 0,
            'engagement_rate': float(agg.get('engagement_rate') or 0),
        }
    return breakdown


def _pct_delta(current, prior):
    if not prior:
        return 0
    if not current:
        return -100
    return round(((current - prior) / prior) * 100, 1)


def _pp_delta(current, prior):
    if current is None or prior is None:
        return 0
    return round(float(current) - float(prior), 2)
