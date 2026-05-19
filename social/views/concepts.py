"""
apps/social/views_concepts.py

Concept and ConceptBatch API views (internal/staff).
"""
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import Concept, ConceptBatch
from ..serializers import ConceptSerializer, ConceptBatchSerializer
from ..status_machines import (
    transition_concept, transition_batch, InvalidTransition,
)


class ConceptViewSet(viewsets.ModelViewSet):
    """
    GET    /api/social/concepts/
    POST   /api/social/concepts/
    GET    /api/social/concepts/{id}/
    PATCH  /api/social/concepts/{id}/
    DELETE /api/social/concepts/{id}/
    POST   /api/social/concepts/{id}/transition/  Explicit status transition
    """
    serializer_class = ConceptSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = Concept.objects.all().select_related('client', 'batch', 'proposed_by')

        status_filter = self.request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)

        client_id = self.request.query_params.get('client')
        if client_id:
            qs = qs.filter(client_id=client_id)

        batch_id = self.request.query_params.get('batch')
        if batch_id:
            qs = qs.filter(batch_id=batch_id)

        return qs

    def perform_create(self, serializer):
        serializer.save(proposed_by=self.request.user)

    def destroy(self, request, *args, **kwargs):
        concept = self.get_object()
        if concept.status != 'raw_idea':
            return Response(
                {'error': 'Only raw_idea concepts can be deleted.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def transition(self, request, pk=None):
        """Explicit status transition with optional kwargs."""
        concept = self.get_object()
        to_status = request.data.get('to_status')
        kwargs = {k: v for k, v in request.data.items() if k != 'to_status'}

        try:
            transition_concept(concept, to_status, **kwargs)
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ConceptSerializer(concept).data)


class ConceptBatchViewSet(viewsets.ModelViewSet):
    """
    GET   /api/social/batches/
    POST  /api/social/batches/
    GET   /api/social/batches/{id}/
    POST  /api/social/batches/{id}/send_to_client/  Finalize + send
    """
    serializer_class = ConceptBatchSerializer
    permission_classes = [IsAuthenticated]
    queryset = ConceptBatch.objects.all().select_related('client')

    @action(detail=True, methods=['post'])
    def send_to_client(self, request, pk=None):
        """Finalize batch: move all preview_ready concepts to 'sent'."""
        batch = self.get_object()

        if batch.status != 'drafting':
            return Response(
                {'error': f'Cannot send batch in status {batch.status}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        preview_ready = batch.concepts.filter(status='preview_ready')
        if not preview_ready.exists():
            return Response(
                {'error': 'Batch has no preview_ready concepts to send.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        for concept in preview_ready:
            try:
                transition_concept(concept, 'sent')
            except InvalidTransition as exc:
                return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        transition_batch(batch, 'sent')

        return Response(ConceptBatchSerializer(batch).data)
