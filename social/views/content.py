"""
apps/social/views_content.py

ContentItem + DateChangeRequest API views (internal/staff).
"""
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import ClientFeed, ContentItem, DateChangeRequest
from ..serializers import ContentItemSerializer, DateChangeRequestSerializer
from ..status_machines import transition_content_item, InvalidTransition


class ContentItemViewSet(viewsets.ModelViewSet):
    serializer_class = ContentItemSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = ContentItem.objects.all().select_related('client', 'owner', 'concept')

        client_id = self.request.query_params.get('client')
        if client_id:
            qs = qs.filter(client_id=client_id)

        platform = self.request.query_params.get('platform')
        if platform:
            qs = qs.filter(platform=platform)

        owner_id = self.request.query_params.get('owner')
        if owner_id:
            qs = qs.filter(owner_id=owner_id)

        date_from = self.request.query_params.get('from')
        if date_from:
            qs = qs.filter(scheduled_at__date__gte=date_from)

        date_to = self.request.query_params.get('to')
        if date_to:
            qs = qs.filter(scheduled_at__date__lte=date_to)

        return qs

    @action(detail=True, methods=['post'])
    def transition(self, request, pk=None):
        item = self.get_object()
        to_status = request.data.get('to_status')
        kwargs = {k: v for k, v in request.data.items() if k != 'to_status'}

        try:
            transition_content_item(item, to_status, **kwargs)
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ContentItemSerializer(item).data)

    @action(detail=True, methods=['post'])
    def deploy(self, request, pk=None):
        """Manual deploy action. Transitions to 'deployed' status."""
        item = self.get_object()

        deployed_asset_url = request.data.get('deployed_asset_url')
        deployed_platform_id = request.data.get('deployed_platform_id')

        try:
            transition_content_item(
                item, 'deployed',
                deployed_asset_url=deployed_asset_url,
                deployed_platform_id=deployed_platform_id,
            )
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ContentItemSerializer(item).data)


class DateChangeRequestViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = DateChangeRequestSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = DateChangeRequest.objects.all().select_related(
            'content_item', 'content_item__client', 'requested_by',
        )
        status_filter = self.request.query_params.get('status', 'pending')
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        dcr = self.get_object()
        if dcr.status != 'pending':
            return Response({'error': f'Already {dcr.status}'}, status=400)

        item = dcr.content_item
        from datetime import datetime
        new_dt = datetime.combine(dcr.requested_date, item.scheduled_at.time())
        item.scheduled_at = new_dt
        item.save()

        dcr.status = 'approved'
        dcr.decision_comment = request.data.get('comment', '')
        dcr.save()

        ClientFeed.objects.create(
            client=item.client,
            event_type='date_change_approved',
            title=f'Date change approved: {item.title}',
            body=f'Moved to {dcr.requested_date}.',
            content_type=ContentType.objects.get_for_model(ContentItem),
            object_id=item.pk,
        )

        return Response(DateChangeRequestSerializer(dcr).data)

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        dcr = self.get_object()
        if dcr.status != 'pending':
            return Response({'error': f'Already {dcr.status}'}, status=400)

        dcr.status = 'declined'
        dcr.decision_comment = request.data.get('comment', '')
        dcr.save()

        ClientFeed.objects.create(
            client=dcr.content_item.client,
            event_type='date_change_declined',
            title=f'Date change declined: {dcr.content_item.title}',
            body=dcr.decision_comment or 'We need to keep the original date for production reasons.',
            content_type=ContentType.objects.get_for_model(ContentItem),
            object_id=dcr.content_item.pk,
        )

        return Response(DateChangeRequestSerializer(dcr).data)
