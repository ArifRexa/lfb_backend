"""
apps/social/views_shoots.py

Shoot + ShootChecklistItem API views (internal/staff).
"""
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import Shoot, ShootChecklistItem
from ..serializers import ShootSerializer, ShootChecklistItemSerializer
from ..status_machines import transition_shoot, InvalidTransition


MAX_SHOOTS_PER_WEEK = 3


class ShootViewSet(viewsets.ModelViewSet):
    serializer_class = ShootSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = Shoot.objects.all().select_related('client').prefetch_related(
            'concepts', 'crew', 'checklist_items', 'shootcrew_set__member',
        )

        date_from = self.request.query_params.get('from')
        if date_from:
            qs = qs.filter(date__gte=date_from)

        date_to = self.request.query_params.get('to')
        if date_to:
            qs = qs.filter(date__lte=date_to)

        client_id = self.request.query_params.get('client')
        if client_id:
            qs = qs.filter(client_id=client_id)

        return qs

    def create(self, request, *args, **kwargs):
        """Enforce 3 shoots/week ceiling."""
        date_str = request.data.get('date')
        if date_str:
            from datetime import datetime, timedelta
            shoot_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            week_start = shoot_date - timedelta(days=shoot_date.weekday())
            week_end = week_start + timedelta(days=6)

            count_in_week = Shoot.objects.filter(
                date__gte=week_start, date__lte=week_end,
            ).exclude(status='cancelled').count()

            if count_in_week >= MAX_SHOOTS_PER_WEEK:
                return Response(
                    {'error': f'Already at capacity ({MAX_SHOOTS_PER_WEEK} shoots) for the week of {week_start}.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        return super().create(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def transition(self, request, pk=None):
        shoot = self.get_object()
        to_status = request.data.get('to_status')
        kwargs = {k: v for k, v in request.data.items() if k != 'to_status'}

        try:
            transition_shoot(shoot, to_status, **kwargs)
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ShootSerializer(shoot).data)


class ShootChecklistItemViewSet(viewsets.ModelViewSet):
    serializer_class = ShootChecklistItemSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        shoot_id = self.kwargs.get('shoot_id')
        return ShootChecklistItem.objects.filter(shoot_id=shoot_id).order_by('sort_order')

    def perform_update(self, serializer):
        item = serializer.save()

        required = item.shoot.checklist_items.exclude(item_type='manual')
        if required.filter(status='pending').count() == 0:
            try:
                transition_shoot(item.shoot, 'ready')
            except InvalidTransition:
                pass
