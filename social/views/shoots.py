"""
apps/social/views_shoots.py

Shoot + ShootChecklistItem API views (internal/staff).
"""

from app.utils.views import BaseModelViewSet
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import Shoot, ShootChecklistItem
from ..serializers import ShootSerializer, ShootChecklistItemSerializer
from ..status_machines import transition_shoot, InvalidTransition


class ShootViewSet(BaseModelViewSet):
    serializer_class = ShootSerializer
    action_querysets = {
        "list": Shoot.objects.all()
        .select_related("client")
        .prefetch_related(
            "concepts",
            "crew",
            "checklist_items",
            "shootcrew_set__member",
        )
    }

    @action(detail=True, methods=["post"])
    def transition(self, request, pk=None):
        shoot = self.get_object()
        to_status = request.data.get("to_status")
        kwargs = {k: v for k, v in request.data.items() if k != "to_status"}

        try:
            transition_shoot(shoot, to_status, **kwargs)
        except InvalidTransition as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ShootSerializer(shoot).data)


class ShootChecklistItemViewSet(viewsets.ModelViewSet):
    serializer_class = ShootChecklistItemSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        shoot_id = self.kwargs.get("shoot_id")
        return ShootChecklistItem.objects.filter(shoot_id=shoot_id).order_by(
            "ordering"
        )

    def perform_update(self, serializer):
        item = serializer.save()

        required = item.shoot.checklist_items.exclude(item_type="manual")
        if required.filter(status="pending").count() == 0:
            try:
                transition_shoot(item.shoot, "ready")
            except InvalidTransition:
                pass
