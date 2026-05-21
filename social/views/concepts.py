"""
apps/social/views_concepts.py

Concept and ConceptBatch API views (internal/staff).
"""

from social.filters import ConceptFilterSet

from app.utils.views import BaseModelViewSet

from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import Concept, ConceptBatch
from ..serializers import ConceptSerializer, ConceptBatchSerializer
from ..status_machines import (
    transition_concept,
    transition_batch,
    InvalidTransition,
)


class ConceptViewSet(BaseModelViewSet):
    filterset_class = ConceptFilterSet
    serializer_class = ConceptSerializer

    queryset = Concept.objects.all().select_related("client", "batch", "proposed_by")

    def destroy(self, request, *args, **kwargs):
        concept = self.get_object()
        if concept.status != "raw_idea":
            return Response(
                {"error": "Only raw_idea concepts can be deleted."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def transition(self, request, pk=None):
        """Explicit status transition with optional kwargs."""
        concept = self.get_object()
        to_status = request.data.get("to_status")
        kwargs = {k: v for k, v in request.data.items() if k != "to_status"}

        try:
            transition_concept(concept, to_status, **kwargs)
        except InvalidTransition as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ConceptSerializer(concept).data)


class ConceptBatchViewSet(BaseModelViewSet):
    serializer_class = ConceptBatchSerializer

    queryset = (
        ConceptBatch.objects.all()
        .select_related(
            "client",
        )
        .prefetch_related(
            "concepts",
        )
    )

    @action(detail=True, methods=["post"])
    def send_to_client(self, request, pk=None):
        """Finalize batch: move all preview_ready concepts to 'sent'."""
        batch = self.get_object()

        if batch.status != "draft":
            return Response(
                {"error": f"Cannot send batch in status {batch.status}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        preview_ready = batch.concepts.filter(status="preview_ready")
        if not preview_ready.exists():
            return Response(
                {"error": "Batch has no preview_ready concepts to send."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        for concept in preview_ready:
            try:
                transition_concept(concept, "sent")
            except InvalidTransition as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        transition_batch(batch, "sent")

        return Response(ConceptBatchSerializer(batch).data)
