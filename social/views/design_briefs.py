"""
apps/social/views_design_briefs.py

StaticDesignBrief API views (internal/staff).
"""
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ..models import StaticDesignBrief
from ..serializers import StaticDesignBriefSerializer
from ..status_machines import transition_design_brief, InvalidTransition


class StaticDesignBriefViewSet(viewsets.ModelViewSet):
    serializer_class = StaticDesignBriefSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = StaticDesignBrief.objects.all().select_related(
            'client', 'assigned_to', 'requester', 'parent_concept',
        )

        status_filter = self.request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)

        assigned_to = self.request.query_params.get('assigned_to')
        if assigned_to:
            qs = qs.filter(assigned_to_id=assigned_to)

        return qs

    def perform_create(self, serializer):
        serializer.save(requester=self.request.user)

    @action(detail=True, methods=['post'])
    def start(self, request, pk=None):
        """Transition queued → in_progress + assign to Mariel (or specified user)."""
        brief = self.get_object()
        try:
            transition_design_brief(
                brief, 'in_progress',
                assigned_to=request.user,
            )
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(StaticDesignBriefSerializer(brief).data)

    @action(detail=True, methods=['post'])
    def submit_for_review(self, request, pk=None):
        """Mariel uploads final asset, transitions in_progress → review."""
        brief = self.get_object()
        final_asset_url = request.data.get('final_asset_url')
        if not final_asset_url:
            return Response({'error': 'final_asset_url required'}, status=400)

        try:
            transition_design_brief(
                brief, 'review',
                final_asset_url=final_asset_url,
            )
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(StaticDesignBriefSerializer(brief).data)

    @action(detail=True, methods=['post'])
    def deliver(self, request, pk=None):
        """Final approval - transition review → delivered."""
        brief = self.get_object()
        try:
            transition_design_brief(brief, 'delivered')
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(StaticDesignBriefSerializer(brief).data)

    @action(detail=True, methods=['post'])
    def request_revision(self, request, pk=None):
        """Reject in review status - transition review → in_progress with comment."""
        brief = self.get_object()
        comment = request.data.get('comment', '')

        try:
            transition_design_brief(
                brief, 'in_progress',
                comment=comment, by_user_id=request.user.id,
            )
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(StaticDesignBriefSerializer(brief).data)

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        """Mariel declines a queued brief - transition in_progress → queued."""
        brief = self.get_object()
        comment = request.data.get('comment', '')

        try:
            transition_design_brief(
                brief, 'queued',
                comment=comment, by_user_id=request.user.id,
            )
        except InvalidTransition as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(StaticDesignBriefSerializer(brief).data)
