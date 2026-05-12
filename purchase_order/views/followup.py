from rest_framework.decorators import action
from rest_framework.response import Response
from app.utils.views import BaseModelViewSet
from purchase_order.models import VendorFollowUpAction, VendorFollowup
from purchase_order.serializers.followup import (
    VendorFollowUpActionSerializer,
    VendorFollowupSerializer,
)
from purchase_order.models import Order
from django.utils import timezone


class VendorFollowUpActionViewSet(BaseModelViewSet):
    queryset = VendorFollowUpAction.objects.select_related("order", "order__vendor")
    serializer_class = VendorFollowUpActionSerializer
    filterset_fields = ["state", "action_type", "order"]
    ordering = ["-created_at"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == "list":
            state = self.request.query_params.get("state")
            if state == "proposed":
                qs = qs.filter(state=VendorFollowUpAction.StateChoices.PROPOSED)
            elif state == "pending":
                qs = qs.filter(
                    state__in=[
                        VendorFollowUpAction.StateChoices.PROPOSED,
                        VendorFollowUpAction.StateChoices.APPROVED,
                    ]
                )
        return qs

    @action(detail=False, methods=["get"])
    def queue(self, request):
        proposed_actions = VendorFollowUpAction.objects.filter(
            state=VendorFollowUpAction.StateChoices.PROPOSED
        ).select_related("order", "order__vendor")

        serializer = VendorFollowUpActionSerializer(proposed_actions, many=True)
        return Response({
            "count": proposed_actions.count(),
            "results": serializer.data
        })

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        action_obj = self.get_object()
        action_obj.state = VendorFollowUpAction.StateChoices.APPROVED
        action_obj.save(update_fields=["state"])
        return Response(VendorFollowUpActionSerializer(action_obj).data)

    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        action_obj = self.get_object()
        from purchase_order.tasks import execute_vendor_followup_action
        execute_vendor_followup_action(action_obj)
        return Response(VendorFollowUpActionSerializer(action_obj).data)

    @action(detail=True, methods=["post"])
    def skip(self, request, pk=None):
        action_obj = self.get_object()
        action_obj.state = VendorFollowUpAction.StateChoices.SKIPPED
        action_obj.save(update_fields=["state"])
        return Response(VendorFollowUpActionSerializer(action_obj).data)

    @action(detail=True, methods=["patch"])
    def update_parameters(self, request, pk=None):
        action_obj = self.get_object()
        old_params = action_obj.parameters.copy()
        parameters = request.data.get("parameters", {})
        action_obj.parameters = {**action_obj.parameters, **parameters}
        action_obj.save(update_fields=["parameters"])

        from purchase_order.services.followup_learning import _learn_from_edit
        _learn_from_edit(action_obj, old_params, parameters)

        return Response(VendorFollowUpActionSerializer(action_obj).data)


class VendorFollowupViewSet(BaseModelViewSet):
    queryset = VendorFollowup.objects.select_related("order")
    serializer_class = VendorFollowupSerializer
    filterset_fields = ["order", "channel"]
    ordering = ["-created_at"]