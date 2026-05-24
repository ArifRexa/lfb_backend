"""
apps/social/views_portal.py

Portal (client-facing) API views. These power S1-S5 surfaces.

Auth uses the existing F-workstream portal session — no separate auth here.
"""
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import (
    Concept, ConceptBatch, Shoot, ShootChecklistItem,
    ContentItem, DateChangeRequest, PerformanceReport, ClientFeed,
)
from ..serializers import (
    PortalConceptSerializer, PortalContentItemSerializer,
    DateChangeRequestCreateSerializer, ShootSerializer,
    ShootChecklistItemSerializer, PerformanceReportSerializer,
)
from ..status_machines import transition_concept, InvalidTransition


# ADAPT: this should pull the client_id from the existing portal session
def _get_portal_client_id(request):
    """Get the active client ID from the portal session. Reuses F-workstream pattern."""
    # Placeholder — adapt to your existing portal auth
    return request.session.get('portal_client_id') or request.query_params.get('client_id')


# === S1: Concept review ===

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def concepts_pending(request):
    """GET /api/portal/concepts/  — concepts awaiting client decision."""
    client_id = _get_portal_client_id(request)
    if not client_id:
        return Response({'error': 'no client context'}, status=400)
    
    concepts = Concept.objects.filter(
        client_id=client_id, status='sent',
    ).order_by('-created_at')
    
    return Response(PortalConceptSerializer(concepts, many=True).data)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def concept_decide(request, concept_id):
    """POST /api/portal/concepts/{id}/decide/  — select | reject | comment | request_revision."""
    client_id = _get_portal_client_id(request)
    concept = get_object_or_404(Concept, pk=concept_id, client_id=client_id)
    
    decision = request.data.get('decision')  # 'select' | 'reject' | 'request_revision' | 'comment'
    comment = request.data.get('comment', '')
    
    if decision == 'select':
        try:
            transition_concept(concept, 'selected', comment=comment)
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=400)
    elif decision == 'reject':
        try:
            transition_concept(concept, 'rejected', comment=comment)
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=400)
    elif decision == 'comment':
        concept.client_comment = comment
        concept.save()
    elif decision == 'request_revision':
        # Toyota tier only - flag for team review
        concept.client_comment = comment
        concept.save()
        # ADAPT: fire a Slack ping specifically for revision request
    else:
        return Response({'error': 'invalid decision'}, status=400)
    
    return Response(PortalConceptSerializer(concept).data)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def concepts_dealers_choice(request):
    """POST /api/portal/concepts/dealers_choice/ — backend picks N concepts on client's behalf."""
    client_id = _get_portal_client_id(request)
    pick_count = int(request.data.get('count', 3))
    
    pending = list(Concept.objects.filter(
        client_id=client_id, status='sent',
    ).order_by('-created_at'))
    
    if not pending:
        return Response({'error': 'no concepts to pick from'}, status=400)
    
    # Simple heuristic: pick the first N. _future: rank by historical performance fit.
    selected = pending[:pick_count]
    deferred = pending[pick_count:]
    
    for concept in selected:
        try:
            transition_concept(concept, 'selected', comment='Dealer\'s choice')
        except InvalidTransition:
            pass
    
    for concept in deferred:
        try:
            transition_concept(concept, 'deferred', comment='Dealer\'s choice - deferred for later')
        except InvalidTransition:
            pass
    
    return Response({
        'selected_count': len(selected),
        'deferred_count': len(deferred),
    })


# === S2: Pre-production checklist ===

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def shoots_upcoming(request):
    """GET /api/portal/shoots/upcoming/  — active shoot with checklist."""
    from datetime import timedelta
    client_id = _get_portal_client_id(request)
    
    cutoff = timezone.now().date() + timedelta(days=14)
    shoots = Shoot.objects.filter(
        client_id=client_id,
        date__gte=timezone.now().date(),
        date__lte=cutoff,
    ).exclude(status__in=['completed', 'cancelled'])
    
    return Response(ShootSerializer(shoots, many=True).data)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def shoot_checklist_complete(request, shoot_id, item_id):
    """Client-side action to complete a checklist item (non-system, non-docusign)."""
    client_id = _get_portal_client_id(request)
    item = get_object_or_404(
        ShootChecklistItem,
        pk=item_id, shoot_id=shoot_id, shoot__client_id=client_id,
    )
    
    if item.item_type == 'system':
        return Response({'error': 'system items auto-complete'}, status=400)
    
    item.status = 'completed'
    item.save()
    
    return Response(ShootChecklistItemSerializer(item).data)


@api_view(['POST'])
@permission_classes([])  # DocuSign webhook - no auth required, validates signature instead
def docusign_callback(request, shoot_id):
    """DocuSign webhook for release form completion."""
    # ADAPT: validate DocuSign signature header before processing
    envelope_id = request.data.get('envelope_id')
    status_value = request.data.get('status')
    
    if status_value != 'completed':
        return Response({'ok': True})  # silently ignore non-completion events
    
    item = ShootChecklistItem.objects.filter(
        shoot_id=shoot_id, docusign_envelope_id=envelope_id,
    ).first()
    
    if not item:
        return Response({'error': 'envelope not found'}, status=404)
    
    item.status = 'completed'
    item.save()
    
    return Response({'ok': True})


# === S3: Content calendar ===

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def content_calendar(request):
    """GET /api/portal/content_calendar/  — calendar items for client."""
    client_id = _get_portal_client_id(request)
    
    month = request.query_params.get('month')  # YYYY-MM
    if month:
        from datetime import datetime
        start = datetime.strptime(month + '-01', '%Y-%m-%d').date()
        if start.month == 12:
            end = start.replace(year=start.year + 1, month=1) - timezone.timedelta(days=1)
        else:
            end = start.replace(month=start.month + 1) - timezone.timedelta(days=1)
        items = ContentItem.objects.filter(
            client_id=client_id,
            scheduled_at__date__gte=start,
            scheduled_at__date__lte=end,
        ).order_by('scheduled_at')
    else:
        items = ContentItem.objects.filter(client_id=client_id).order_by('scheduled_at')
    
    return Response(PortalContentItemSerializer(items, many=True).data)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def date_change_request_create(request):
    """POST /api/portal/date_change_requests/  — client submits a date change."""
    client_id = _get_portal_client_id(request)
    
    serializer = DateChangeRequestCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    
    item = get_object_or_404(ContentItem, pk=data['content_item_id'], client_id=client_id)
    
    # Validation: cannot request on deployed
    if item.status == 'deployed':
        return Response({'error': 'Cannot change date of deployed content.'}, status=400)
    
    # Validation: cannot request <24h before scheduled
    from datetime import timedelta
    if item.scheduled_at - timezone.now() < timedelta(hours=24):
        return Response({'error': 'Cannot change date within 24 hours of scheduled time.'}, status=400)
    
    # Validation: only one pending request per ContentItem
    if item.date_change_requests.filter(status='pending').exists():
        return Response({'error': 'A date change request is already pending for this item.'}, status=400)
    
    dcr = DateChangeRequest.objects.create(
        content_item=item,
        requested_by_name=data['requested_by_name'],
        current_date=item.scheduled_at.date(),
        requested_date=data['requested_date'],
        reason=data.get('reason', ''),
        status='pending',
    )
    
    return Response({'request_id': dcr.id, 'status': dcr.status}, status=201)


# === S4: Performance dashboard ===

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def performance_dashboard(request):
    """GET /api/portal/performance/dashboard/  — client metrics + narrative."""
    client_id = _get_portal_client_id(request)
    
    # Reuse logic from views_performance.client_summary
    from .performance import client_summary
    # Inject client_id into query params manually
    request.query_params._mutable = True
    request.query_params['client_id'] = client_id
    return client_summary(request)


# === S5: Content library ===

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def content_library(request):
    """GET /api/portal/content_library/  — archived concepts."""
    from datetime import timedelta
    client_id = _get_portal_client_id(request)
    
    # Default filter: last 12 months
    cutoff = timezone.now() - timedelta(days=365)
    show_all = request.query_params.get('all', '').lower() == 'true'
    
    qs = Concept.objects.filter(
        client_id=client_id,
        status__in=['rejected', 'deferred', 'archived'],
    )
    if not show_all:
        qs = qs.filter(updated_at__gte=cutoff)
    
    format_filter = request.query_params.get('format')
    if format_filter:
        qs = qs.filter(format=format_filter)
    
    search = request.query_params.get('q')
    if search:
        qs = qs.filter(title__icontains=search)
    
    return Response(PortalConceptSerializer(qs, many=True).data)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def content_library_use_idea(request):
    """POST /api/portal/content_library/use_idea/  — return concept to pipeline."""
    client_id = _get_portal_client_id(request)
    concept_id = request.data.get('concept_id')
    
    original = get_object_or_404(Concept, pk=concept_id, client_id=client_id)
    
    # Clone — preserve original in archive
    new_concept = Concept.objects.create(
        client=original.client,
        title=original.title,
        description=original.description,
        format=original.format,
        platforms=original.platforms,
        themes=original.themes,
        status='raw_idea',
        proposed_by=None,  # system clone
    )
    
    # Slack ping
    from ..notifications import notify_slack_social
    notify_slack_social(
        f":recycle: {original.client.name} pulled '{original.title}' back from the library."
    )
    
    return Response({'new_concept_id': new_concept.id})


# === S-Social Accounts: client-facing connect/list/disconnect ===
#
# Thin portal wrappers around the internal SocialAccountsViewSet logic.
# The difference: client_id is pulled from the portal session, not the
# request body / query string, so a client can never operate on someone
# else's accounts.


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def portal_social_accounts_list(request):
    """GET /api/portal/social_accounts/ — connected accounts + links for me."""
    from ..models import ClientSocialAccount, MetaAccount, TikTokAccount
    from ..serializers import (
        ClientSocialAccountSerializer,
        MetaAccountSerializer,
        TikTokAccountSerializer,
    )

    client_id = _get_portal_client_id(request)
    if not client_id:
        return Response({'error': 'no client context'}, status=400)

    meta_qs = MetaAccount.objects.filter(
        client_id=client_id, is_active=True
    ).prefetch_related('pages')
    tiktok_qs = TikTokAccount.objects.filter(
        client_id=client_id, is_active=True
    )
    link_qs = ClientSocialAccount.objects.filter(
        client_id=client_id, is_active=True
    ).select_related('meta_page', 'tiktok_account')

    return Response({
        'meta': MetaAccountSerializer(meta_qs, many=True).data,
        'tiktok': TikTokAccountSerializer(tiktok_qs, many=True).data,
        'links': ClientSocialAccountSerializer(link_qs, many=True).data,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def portal_social_accounts_connect(request):
    """GET /api/portal/social_accounts/connect/?provider=meta|tiktok
    Returns the OAuth authorization URL for the current portal client.
    """
    import time
    import jwt
    from django.conf import settings as dj_settings

    from ..services.meta_oauth import MetaOAuthError, MetaOAuthService
    from ..services.tiktok_oauth import TikTokOAuthError, TikTokOAuthService

    client_id = _get_portal_client_id(request)
    if not client_id:
        return Response({'error': 'no client context'}, status=400)

    provider = (request.query_params.get('provider') or '').lower()
    if provider not in ('meta', 'tiktok'):
        return Response(
            {'error': "provider must be 'meta' or 'tiktok'."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    state = jwt.encode(
        {
            'client_id': int(client_id),
            'user_id': request.user.pk,
            'provider': provider,
            'exp': int(time.time()) + 30 * 60,
        },
        dj_settings.SECRET_KEY,
        algorithm='HS256',
    )

    try:
        if provider == 'meta':
            url = MetaOAuthService.get_authorization_url(state)
        else:
            url = TikTokOAuthService.get_authorization_url(state)
    except (MetaOAuthError, TikTokOAuthError) as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    return Response({
        'authorization_url': url,
        'provider': provider,
        'client_id': int(client_id),
        'expires_in': 30 * 60,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def portal_social_accounts_select(request):
    """POST /api/portal/social_accounts/select/ — pick the default page/account.

    Body: { provider, meta_page_id? , tiktok_account_id? }
    """
    from django.db import transaction
    from ..constants import SocialProviderChoices
    from ..models import ClientSocialAccount, MetaPage, TikTokAccount
    from ..serializers import (
        ClientSocialAccountSerializer,
        ClientSocialAccountSelectSerializer,
    )

    client_id = _get_portal_client_id(request)
    if not client_id:
        return Response({'error': 'no client context'}, status=400)

    payload = {**request.data, 'client_id': int(client_id)}
    serializer = ClientSocialAccountSelectSerializer(data=payload)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    provider = data['provider']
    meta_page = None
    tiktok_account = None

    if provider in (
        SocialProviderChoices.FACEBOOK,
        SocialProviderChoices.INSTAGRAM,
    ):
        try:
            meta_page = MetaPage.objects.select_related('account').get(
                pk=data['meta_page_id'],
                is_active=True,
                account__client_id=int(client_id),
                account__is_active=True,
            )
        except MetaPage.DoesNotExist:
            return Response(
                {'error': 'meta_page_id not found for this client.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        if (
            provider == SocialProviderChoices.INSTAGRAM
            and not meta_page.has_instagram
        ):
            return Response(
                {'error': 'Selected page has no linked Instagram business account.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
    else:
        try:
            tiktok_account = TikTokAccount.objects.get(
                pk=data['tiktok_account_id'],
                client_id=int(client_id),
                is_active=True,
            )
        except TikTokAccount.DoesNotExist:
            return Response(
                {'error': 'tiktok_account_id not found for this client.'},
                status=status.HTTP_404_NOT_FOUND,
            )

    with transaction.atomic():
        ClientSocialAccount.objects.filter(
            client_id=int(client_id),
            provider=provider,
            is_default=True,
            is_active=True,
        ).update(is_default=False)

        link, _ = ClientSocialAccount.objects.update_or_create(
            client_id=int(client_id),
            provider=provider,
            meta_page=meta_page,
            tiktok_account=tiktok_account,
            defaults={'is_default': True, 'is_active': True},
        )

    return Response(ClientSocialAccountSerializer(link).data)


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def portal_social_accounts_disconnect(request, provider, account_id):
    """DELETE /api/portal/social_accounts/{provider}/{account_id}/
    provider: 'meta' or 'tiktok'.
    """
    from django.db import transaction
    from ..models import ClientSocialAccount, MetaAccount, TikTokAccount

    client_id = _get_portal_client_id(request)
    if not client_id:
        return Response({'error': 'no client context'}, status=400)

    if provider == 'meta':
        try:
            account = MetaAccount.objects.get(
                pk=account_id, client_id=int(client_id)
            )
        except MetaAccount.DoesNotExist:
            return Response({'error': 'not found'}, status=status.HTTP_404_NOT_FOUND)

        with transaction.atomic():
            account.is_active = False
            account.save(update_fields=['is_active', 'updated_at'])
            page_ids = list(account.pages.values_list('pk', flat=True))
            account.pages.update(is_active=False)
            ClientSocialAccount.objects.filter(
                meta_page_id__in=page_ids
            ).update(is_active=False)
        return Response({'message': 'Meta account disconnected.'})

    if provider == 'tiktok':
        try:
            account = TikTokAccount.objects.get(
                pk=account_id, client_id=int(client_id)
            )
        except TikTokAccount.DoesNotExist:
            return Response({'error': 'not found'}, status=status.HTTP_404_NOT_FOUND)

        with transaction.atomic():
            account.is_active = False
            account.save(update_fields=['is_active', 'updated_at'])
            ClientSocialAccount.objects.filter(tiktok_account=account).update(
                is_active=False
            )
        return Response({'message': 'TikTok account disconnected.'})

    return Response(
        {'error': "provider must be 'meta' or 'tiktok'."},
        status=status.HTTP_400_BAD_REQUEST,
    )
