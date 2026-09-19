"""
AI Agents Views

Views for chat session management - only accessible to management roles.
"""
from django.db.models import Q
from django.utils import timezone
from rest_framework import decorators, response, status
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiResponse

from app.utils.views import BaseListView, BaseModelViewSet
from ai_agents.models import ActionItemBadge, Badge, BadgeType, ChatSession, ChatMessage, BusinessSession, BusinessMessage, WorkflowDraft
from ai_agents.serializers import (
    ActionItemBadgeAcceptSerializer,
    ActionItemBadgeDelegateSerializer,
    ActionItemBadgeLinkSerializer,
    ActionItemBadgeListSerializer,
    ActionItemBadgeRejectSerializer,
    BadgeApplyOptionSerializer,
    BadgeBatchResolveSerializer,
    BadgeDetailSerializer,
    BadgeEscalateSerializer,
    BadgeListSerializer,
    BadgeResolveSerializer,
    BadgeSnoozeSerializer,
    AuditBadgeSerializer,
    ChatSessionListSerializer,
    ChatSessionDetailSerializer,
    ChatMessageSerializer,
    BusinessSessionListSerializer,
    BusinessSessionDetailSerializer,
    BusinessSessionUpdateSerializer,
    BusinessMessageSerializer,
    WorkflowDraftCommitSerializer,
    WorkflowDraftDetailSerializer,
    WorkflowDraftListSerializer,
)
from ai_agents.filters import BadgeFilterSet, ChatSessionFilterSet, BusinessSessionFilterSet
from user.constants import UserRoleChoices


# Roles that can view chat history
MANAGEMENT_ROLES = [
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
    UserRoleChoices.DESIGN_LEAD,
    UserRoleChoices.PRODUCTION_LEAD,
    UserRoleChoices.PHOTOGRAPHER_LEAD,
]


def filter_chat_sessions(user):
    """
    Filter chat sessions based on user role.

    - OWNER: Can see all chat sessions
    - PROJECT_MANAGER: Can see all chat sessions
    - LEADs: Can see chat sessions where they are involved in the related project
    """
    role = user.role

    # Owner and PM can see everything
    if role in [UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER]:
        return Q()

    # Leads can see chats related to their projects
    if role in [
        UserRoleChoices.DESIGN_LEAD,
        UserRoleChoices.PRODUCTION_LEAD,
        UserRoleChoices.PHOTOGRAPHER_LEAD
    ]:
        return Q(
            Q(project__tasks__assignee=user) |
            Q(project__tasks__assigned_by=user) |
            Q(project__tasks__assignee__superior=user)
        )

    # Default: no access
    return Q(pk__in=[])


# Define audience lookups for different roles
role_audience_lookups = {
    UserRoleChoices.OWNER: lambda user: Q(),
    UserRoleChoices.PROJECT_MANAGER: lambda user: Q(),
    UserRoleChoices.DESIGN_LEAD: filter_chat_sessions,
    UserRoleChoices.PRODUCTION_LEAD: filter_chat_sessions,
    UserRoleChoices.PHOTOGRAPHER_LEAD: filter_chat_sessions,
}


class ChatSessionViewSet(BaseModelViewSet):
    """
    ViewSet for viewing chat sessions.

    Only accessible to management roles (Owner, PM, Leads).

    Features:
    - List all chat sessions with filters
    - View detailed chat session with messages
    - Filter by client, project, status, date range
    """

    queryset = ChatSession.objects.all().select_related(
        "user", "project"
    ).prefetch_related("messages", "events")

    serializer_class = ChatSessionListSerializer
    filterset_class = ChatSessionFilterSet
    audience_lookups = role_audience_lookups
    search_fields = ["user__name", "user__email", "project__code", "project__name", "session_id"]
    ordering = ["-started_at"]

    # Use different serializer for detail view
    action_serializers = {
        "retrieve": ChatSessionDetailSerializer,
    }

    def get_queryset(self):
        """Filter queryset based on user role."""
        user = self.request.user

        # Check if user has management role
        if user.role not in MANAGEMENT_ROLES:
            # Return empty queryset for non-management users
            return ChatSession.objects.none()

        # Apply role-based filtering
        queryset = super().get_queryset()

        # Owner and PM see all
        if user.role in [UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER]:
            return queryset

        # Leads see only sessions related to their projects
        return queryset.filter(
            Q(project__tasks__assignee=user) |
            Q(project__tasks__assigned_by=user) |
            Q(project__tasks__assignee__superior=user)
        ).distinct()

    @extend_schema(
        summary="Get messages for a chat session",
        description="Retrieve all messages for a specific chat session",
        responses={200: ChatMessageSerializer(many=True)}
    )
    @decorators.action(detail=True, methods=["get"], url_path="messages")
    def messages(self, request, pk=None):
        """
        Get all messages for a specific chat session.

        Returns messages in chronological order.
        """
        try:
            session = self.get_object()
            messages = ChatMessage.objects.filter(session=session).order_by("sequence_number")
            serializer = ChatMessageSerializer(messages, many=True)
            return response.Response(serializer.data)
        except ChatSession.DoesNotExist:
            return response.Response(
                {"error": "Chat session not found"},
                status=status.HTTP_404_NOT_FOUND
            )

    @extend_schema(
        summary="Get chat statistics",
        description="Get statistics about chat sessions",
        parameters=[
            OpenApiParameter(name="user", description="Filter by user ID", required=False, type=int),
            OpenApiParameter(name="status", description="Filter by status", required=False, type=str),
        ],
    )
    @decorators.action(detail=False, methods=["get"], url_path="statistics")
    def statistics(self, request):
        """
        Get statistics about chat sessions.

        Returns counts by status, project creation rate, etc.
        """
        # Filter based on query params and permissions
        queryset = self.filter_queryset(self.get_queryset())

        # Calculate stats
        total_sessions = queryset.count()
        completed_sessions = queryset.filter(status="completed").count()
        active_sessions = queryset.filter(status="active").count()
        projects_created = queryset.filter(project_created=True).count()

        from django.db.models import Avg

        avg_messages = queryset.aggregate(avg_messages=Avg("message_count"))["avg_messages"] or 0

        stats = {
            "total_sessions": total_sessions,
            "active_sessions": active_sessions,
            "completed_sessions": completed_sessions,
            "abandoned_sessions": queryset.filter(status="abandoned").count(),
            "error_sessions": queryset.filter(status="error").count(),
            "projects_created": projects_created,
            "project_creation_rate": round((projects_created / total_sessions * 100), 2) if total_sessions > 0 else 0,
            "average_messages_per_session": round(avg_messages, 2),
        }

        return response.Response(stats)


# =============================================================================
# Business Session Views
# =============================================================================

# Roles allowed to use the business assistant
BUSINESS_ASSISTANT_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
]


class BusinessSessionViewSet(BaseModelViewSet):
    """
    ViewSet for business assistant sessions.

    Features:
    - Every user (any role) can only view/update/delete their OWN sessions
    - Chat history is private — role does not grant cross-user visibility
    - Soft delete support (sessions are marked as deleted, not removed)
    - Title update support

    Endpoints:
    - GET /api/v1/ai-agents/business-sessions/ - List sessions
    - GET /api/v1/ai-agents/business-sessions/{id}/ - Get session detail
    - PATCH /api/v1/ai-agents/business-sessions/{id}/ - Update title
    - DELETE /api/v1/ai-agents/business-sessions/{id}/ - Soft delete
    - GET /api/v1/ai-agents/business-sessions/{id}/messages/ - Get messages
    - POST /api/v1/ai-agents/business-sessions/{id}/restore/ - Restore deleted session
    - GET /api/v1/ai-agents/business-sessions/deleted/ - List deleted sessions
    """

    queryset = BusinessSession.objects.all().select_related(
        "user"
    ).prefetch_related("messages", "operations")

    serializer_class = BusinessSessionListSerializer
    filterset_class = BusinessSessionFilterSet
    search_fields = ["session_id", "user__name", "user__email", "title"]
    ordering = ["-last_activity_at"]

    action_serializers = {
        "retrieve": BusinessSessionDetailSerializer,
        "update": BusinessSessionUpdateSerializer,
        "partial_update": BusinessSessionUpdateSerializer,
    }

    def get_queryset(self):
        """
        Filter sessions to the requesting user's own sessions only.
        Chat history is private — no role grants visibility into other users' sessions.
        """
        user = self.request.user
        queryset = super().get_queryset()

        if self.action != "deleted":
            queryset = queryset.filter(is_deleted=False)

        return queryset.filter(user=user)

    def perform_update(self, serializer):
        """Handle session update (title change)."""
        serializer.save()

    def perform_destroy(self, instance):
        """
        Soft delete - mark session as deleted instead of removing from database.
        This preserves chat history for audit/logging purposes.
        """
        instance.is_deleted = True
        instance.status = BusinessSession.Status.ABANDONED
        instance.save(update_fields=["is_deleted", "status", "updated_at"])

    @extend_schema(
        summary="Update session title",
        description="Update the title of a business session",
        request=BusinessSessionUpdateSerializer,
        responses={200: BusinessSessionDetailSerializer}
    )
    def partial_update(self, request, *args, **kwargs):
        """Allow partial update (primarily for title)."""
        return super().partial_update(request, *args, **kwargs)

    @extend_schema(
        summary="Get messages for a business session",
        description="Retrieve all messages for a specific business session using pk or session_id",
        responses={200: BusinessMessageSerializer(many=True)}
    )
    @decorators.action(detail=True, methods=["get"], url_path="messages")
    def messages(self, request, pk=None):
        """
        Get all messages for a specific business session.
        Accepts either pk (integer) or session_id (UUID string).
        """
        # Check if pk is numeric (database pk) or session_id string
        try:
            int(pk)
            session = self.get_object()
        except (ValueError, TypeError):
            # pk is not numeric, treat as session_id
            session = self.get_queryset().filter(session_id=pk).first()
            if not session:
                return response.Response(
                    {"error": "Business session not found"},
                    status=status.HTTP_404_NOT_FOUND
                )

        messages = BusinessMessage.objects.filter(
            session=session
        ).order_by("sequence_number")
        serializer = BusinessMessageSerializer(messages, many=True)
        return response.Response(serializer.data)

    @extend_schema(
        summary="List deleted sessions",
        description="Get all soft-deleted sessions for the current user",
        responses={200: BusinessSessionListSerializer(many=True)}
    )
    @decorators.action(detail=False, methods=["get"], url_path="deleted")
    def deleted(self, request):
        """List soft-deleted sessions belonging to the current user."""
        user = request.user
        queryset = BusinessSession.objects.filter(is_deleted=True, user=user)
        queryset = queryset.select_related("user").prefetch_related("messages")
        serializer = BusinessSessionListSerializer(queryset, many=True)
        return response.Response(serializer.data)

    @extend_schema(
        summary="Restore deleted session",
        description="Restore a soft-deleted session",
        responses={
            200: BusinessSessionDetailSerializer,
            404: OpenApiResponse(description="Session not found"),
        }
    )
    @decorators.action(detail=True, methods=["post"], url_path="restore")
    def restore(self, request, pk=None):
        """Restore a soft-deleted session (owner only)."""
        try:
            user = request.user
            session = BusinessSession.objects.get(pk=pk, user=user)

            if not session.is_deleted:
                return response.Response(
                    {"error": "Session is not deleted"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Restore session
            session.is_deleted = False
            session.status = BusinessSession.Status.ACTIVE
            session.save(update_fields=["is_deleted", "status", "updated_at"])

            serializer = BusinessSessionDetailSerializer(session)
            return response.Response(serializer.data)

        except BusinessSession.DoesNotExist:
            return response.Response(
                {"error": "Session not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

    @extend_schema(
        summary="Permanently delete session",
        description="Permanently delete a session and all its messages (admin only)",
        responses={
            204: OpenApiResponse(description="Session permanently deleted"),
            403: OpenApiResponse(description="Permission denied"),
            404: OpenApiResponse(description="Session not found"),
        }
    )
    @decorators.action(detail=True, methods=["delete"], url_path="permanent-delete")
    def permanent_delete(self, request, pk=None):
        """
        Permanently delete a session (admin only).
        This removes the session and all messages from the database.
        """
        user = request.user

        # Only admins can permanently delete
        if user.role not in [UserRoleChoices.SUPER_ADMIN, UserRoleChoices.ADMIN]:
            return response.Response(
                {"error": "Only administrators can permanently delete sessions"},
                status=status.HTTP_403_FORBIDDEN
            )

        try:
            session = BusinessSession.objects.get(pk=pk, user=request.user)
            session.delete()
            return response.Response(status=status.HTTP_204_NO_CONTENT)
        except BusinessSession.DoesNotExist:
            return response.Response(
                {"error": "Session not found"},
                status=status.HTTP_404_NOT_FOUND,
            )


# ---------------------------------------------------------------------------
# Badge ViewSet
# ---------------------------------------------------------------------------


class BadgeViewSet(BaseModelViewSet):
    """
    Badge CRUD + custom actions.

    Endpoints:
      GET    /badges/              — List badges (filtered by current user by default)
      GET    /badges/{id}/         — Badge detail
      POST   /badges/{id}/resolve/  — Manually resolve a badge
      POST   /badges/{id}/escalate/ — Escalate a blocking badge to another user
      GET    /badges/count/         — Badge count summary for nav avatar
      GET    /badges/digest/        — Grouped badge digest (3 sections)
      GET    /badges/for-object/    — All badges for a specific object
    """

    serializer_class = BadgeListSerializer
    filterset_class = BadgeFilterSet
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    action_serializers = {
        "retrieve": BadgeDetailSerializer,
    }

    @staticmethod
    def _user_inbox_q(user):
        return Q(owner=user) | Q(routed_to=user) | Q(escalated_to=user)

    @classmethod
    def _can_escalate_badge(cls, user, badge):
        return (
            badge.owner_id == user.id
            or badge.escalated_to_id == user.id
            or badge.routed_to.filter(pk=user.pk).exists()
        )

    def _active_badge_qs(self):
        """Base queryset that excludes currently-snoozed badges.

        Snoozed badges stay OPEN in the DB (so the engine's duplicate-guard
        works) but are hidden from the user's queue until snoozed_until expires.
        Pass ``?show_snoozed=1`` to include them (e.g. for admin review).
        """
        from django.utils import timezone
        now = timezone.now()
        qs = Badge.objects.select_related(
            "owner", "content_type", "escalated_to",
        ).prefetch_related("routed_to").order_by("-created_at")

        if not self.request.query_params.get("show_snoozed"):
            qs = qs.filter(
                Q(snoozed_until__isnull=True) | Q(snoozed_until__lte=now)
            )
        return qs

    def get_queryset(self):
        qs = self._active_badge_qs()

        user = self.request.user
        # The Badge Inbox is a personal work queue for every role. Company-wide
        # audit visibility belongs to the management dashboard, not the inbox.
        return qs.filter(self._user_inbox_q(user)).distinct()

    @extend_schema(
        description="Get badge count summary for the current user's nav avatar.",
        responses={200: dict},
    )
    @decorators.action(detail=False, methods=["get"], url_path="count")
    def count(self, request):
        """Badge count for nav avatar."""
        from django.db.models import Count
        from django.utils import timezone

        now = timezone.now()
        # Exclude snoozed badges from the nav count so users aren't
        # alerted about items they've intentionally postponed.
        user_badges = Badge.objects.filter(
            self._user_inbox_q(request.user),
            resolved_at__isnull=True,
        ).filter(
            Q(snoozed_until__isnull=True) | Q(snoozed_until__lte=now)
        )
        counts = user_badges.aggregate(
            blocking=Count("id", filter=Q(badge_type="blocking"), distinct=True),
            warning=Count("id", filter=Q(badge_type="warning"), distinct=True),
            info=Count("id", filter=Q(badge_type="info"), distinct=True),
            bravo_can_help=Count("id", filter=Q(badge_type="bravo"), distinct=True),
            total=Count("id", distinct=True),
        )
        counts["needs_attention"] = counts["blocking"] + counts["warning"]
        return response.Response(counts)

    @extend_schema(
        description="Manually resolve a badge.",
        request=BadgeResolveSerializer,
        responses={200: BadgeDetailSerializer},
    )
    @decorators.action(detail=True, methods=["post"], url_path="resolve")
    def resolve(self, request, pk=None):
        """Resolve a badge manually."""
        badge = self.get_object()
        if badge.rule_key.startswith("audit_"):
            return response.Response(
                {
                    "error": (
                        "Audit badges must be resolved with one of their "
                        "resolution_options or forwarded."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if badge.is_resolved:
            return response.Response(
                {"error": "Badge is already resolved"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = request.user
        _manager_roles = [
            UserRoleChoices.SUPER_ADMIN, UserRoleChoices.ADMIN,
            UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER,
        ]
        can_resolve = (
            badge.owner_id == user.id
            or badge.escalated_to_id == user.id
            or badge.routed_to.filter(pk=user.pk).exists()
            or user.role in _manager_roles
        )
        if not can_resolve:
            return response.Response(
                {"error": "Only the badge owner or a manager can resolve this badge."},
                status=status.HTTP_403_FORBIDDEN,
            )

        ser = BadgeResolveSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        badge.resolve(
            method=ser.validated_data["resolution_method"],
            note=ser.validated_data.get("resolution_note", ""),
            recheck_parent=False,
            manual_dismiss=True,
        )
        data = BadgeDetailSerializer(badge, context={"request": request}).data
        data["message"] = "Badge marked as resolved."
        return response.Response(data)

    @extend_schema(
        description="Escalate a blocking badge to another user.",
        request=BadgeEscalateSerializer,
        responses={200: BadgeDetailSerializer},
    )
    @decorators.action(detail=True, methods=["post"], url_path="escalate")
    def escalate(self, request, pk=None):
        """Escalate a badge to another user."""
        badge = self.get_object()
        if badge.is_resolved:
            return response.Response(
                {"error": "Badge is already resolved"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = request.user
        if not self._can_escalate_badge(user, badge):
            return response.Response(
                {"error": "Only the badge owner or a routed/escalated user can escalate this badge."},
                status=status.HTTP_403_FORBIDDEN,
            )

        ser = BadgeEscalateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        from user.models import User
        try:
            target = User.objects.get(id=ser.validated_data["escalate_to"])
        except User.DoesNotExist:
            return response.Response(
                {"error": f"User {ser.validated_data['escalate_to']} not found"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if target.id == user.id:
            return response.Response(
                {"error": "Cannot escalate a badge to yourself."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        badge.escalate(target)
        reason = ser.validated_data.get("reason", "")
        if reason:
            badge.resolution_note = (
                (badge.resolution_note or "") + f"\n[escalation reason] {reason}"
            )
            badge.save(update_fields=["resolution_note", "updated_at"])

        data = BadgeDetailSerializer(badge, context={"request": request}).data
        data["message"] = f"Badge escalated to {target.name}."
        return response.Response(data)

    @extend_schema(
        description="Get badge digest grouped into 3 sections.",
        responses={200: dict},
    )
    @decorators.action(detail=False, methods=["get"], url_path="digest")
    def digest(self, request):
        """Current user's badge digest (same format as morning digest)."""
        from django.utils import timezone
        now = timezone.now()
        snooze_filter = Q(snoozed_until__isnull=True) | Q(snoozed_until__lte=now)

        open_badges = list(Badge.objects.filter(
            self._user_inbox_q(request.user),
            resolved_at__isnull=True,
        ).filter(snooze_filter).distinct().select_related("content_type").order_by(
            "-badge_type", "-created_at"
        ))

        # Escalated badges where user is only escalated_to (not owner/routed) are
        # already included via _user_inbox_q; keep needs_attention type filter.
        needs_attention = [b for b in open_badges if b.badge_type in ("blocking", "warning")]
        bravo_can_help = [b for b in open_badges if b.badge_type == "bravo"]
        low_priority = [b for b in open_badges if b.badge_type == "info"]

        serializer = BadgeListSerializer
        ser_ctx = {"request": request}

        return response.Response({
            "needs_attention": serializer(needs_attention, many=True, context=ser_ctx).data,
            "bravo_can_help": serializer(bravo_can_help, many=True, context=ser_ctx).data,
            "low_priority": serializer(low_priority, many=True, context=ser_ctx).data,
            "summary": {
                "needs_attention": len(needs_attention),
                "bravo_can_help": len(bravo_can_help),
                "low_priority": len(low_priority),
                "total": len(needs_attention) + len(bravo_can_help) + len(low_priority),
            },
        })

    @extend_schema(
        description=(
            "Apply one of the badge's resolution_options. The interactive "
            "badge pattern: detect a gap, present 2-3 options, the user "
            "picks one, the system handles the work atomically."
        ),
        request=BadgeApplyOptionSerializer,
        responses={
            200: BadgeDetailSerializer,
            400: OpenApiResponse(description="Invalid option_key or args, or handler error"),
        },
    )
    @decorators.action(detail=True, methods=["post"], url_path="apply-option")
    def apply_option(self, request, pk=None):
        """Pick one of the multiple-choice options on this badge."""
        from ai_agents.services.badge_actions import apply_option as dispatch

        badge = self.get_object()
        ser = BadgeApplyOptionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        success, result, error = dispatch(
            badge,
            ser.validated_data["option_key"],
            ser.validated_data.get("args") or {},
        )
        if not success:
            return response.Response(
                {"error": error},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Refresh in case the handler resolved or mutated badge state.
        badge.refresh_from_db()
        data = BadgeDetailSerializer(badge).data
        data["result"] = result
        return response.Response(data)

    @extend_schema(
        description=(
            "Batch-resolve multiple open vertical badges with the same "
            "vertical chip (Badge-4)."
        ),
        request=BadgeBatchResolveSerializer,
        responses={
            200: dict,
            400: OpenApiResponse(description="Invalid payload or handler error"),
        },
    )
    @decorators.action(detail=False, methods=["post"], url_path="batch-resolve")
    def batch_resolve(self, request):
        from ai_agents.services.badge_actions import batch_resolve_vertical_badges

        ser = BadgeBatchResolveSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            result = batch_resolve_vertical_badges(
                request.user,
                ser.validated_data["badge_ids"],
                ser.validated_data["vertical"],
            )
        except ValueError as exc:
            return response.Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return response.Response(result)

    @extend_schema(
        description=(
            "Gamification stats for the current user: resolved today, "
            "streak, XP, open badge breakdown, resolution method split."
        ),
        responses={200: dict},
    )
    @decorators.action(detail=False, methods=["get"], url_path="gamification")
    def gamification(self, request):
        """Badge gamification stats for the current user.

        level, streak_days, and xp_total are served from persisted UserBadgeStats
        so they survive across requests without expensive full-history queries.
        resolved_today and open breakdowns are computed fresh.
        """
        from django.db.models import Count
        from ai_agents.models import UserBadgeStats

        user = request.user
        today = timezone.localdate()

        # --- Persisted stats (cheap) ---
        try:
            stats = UserBadgeStats.objects.get(user=user)
            level = stats.level
            streak_days = stats.streak_days
            xp_total = stats.xp_total
            total_resolved_persisted = stats.total_resolved
        except UserBadgeStats.DoesNotExist:
            level = 1
            streak_days = 0
            xp_total = 0
            total_resolved_persisted = 0

        # --- Fresh current-day stats ---
        resolved_today_qs = Badge.objects.filter(
            owner=user,
            resolved_at__date=today,
        )
        resolved_today = resolved_today_qs.count()

        by_method = resolved_today_qs.values("resolution_method").annotate(n=Count("id"))
        method_map = {r["resolution_method"]: r["n"] for r in by_method}

        # Total resolved from DB (includes auto-resolved; for display only)
        total_resolved = Badge.objects.filter(owner=user, resolved_at__isnull=False).count()

        user_open_qs = Badge.objects.filter(owner=user, resolved_at__isnull=True)
        open_count = user_open_qs.count()
        flagged_count = user_open_qs.filter(escalated=True).count()

        by_type = user_open_qs.values("badge_type").annotate(n=Count("id"))
        type_map = {r["badge_type"]: r["n"] for r in by_type}

        xp_weights = {"blocking": 20, "warning": 15, "info": 10, "bravo": 10}
        # xp_today counts only active (human) resolves for the day
        xp_today = sum(
            xp_weights.get(b.badge_type, 10)
            for b in resolved_today_qs.filter(resolution_method="human").only("badge_type")
        )

        return response.Response({
            "resolved_today": resolved_today,
            "open_count": open_count,
            "flagged_count": flagged_count,
            "total_resolved_ever": total_resolved,
            "streak_days": streak_days,
            "level": level,
            "xp_total": xp_total,
            "xp_today": xp_today,
            "open_by_type": {
                "blocking": type_map.get("blocking", 0),
                "warning": type_map.get("warning", 0),
                "info": type_map.get("info", 0),
                "bravo": type_map.get("bravo", 0),
            },
            "resolved_by_method_today": {
                "human": method_map.get("human", 0),
                "bravo": method_map.get("bravo", 0),
                "auto": method_map.get("auto", 0),
            },
        })

    @extend_schema(
        description="Get all badges for a specific object.",
        parameters=[
            OpenApiParameter(name="content_type", description="Model name (e.g. 'project')", type=str),
            OpenApiParameter(name="app_label", description="App label (e.g. 'project')", type=str),
            OpenApiParameter(name="object_id", description="Object ID", type=int),
        ],
        responses={200: BadgeListSerializer(many=True)},
    )
    @decorators.action(detail=False, methods=["get"], url_path="for-object")
    def for_object(self, request):
        """All badges for a specific object."""
        from django.contrib.contenttypes.models import ContentType

        model_name = request.query_params.get("content_type")
        app_label = request.query_params.get("app_label")
        object_id = request.query_params.get("object_id")

        if not model_name or not object_id:
            return response.Response(
                {"error": "content_type and object_id are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ct_kwargs = {"model": model_name}
            if app_label:
                ct_kwargs["app_label"] = app_label
            ct = ContentType.objects.get(**ct_kwargs)
        except ContentType.DoesNotExist:
            return response.Response(
                {"error": f"Unknown content type: {model_name}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        badges = self.get_queryset().filter(
            content_type=ct,
            object_id=object_id,
        )

        return response.Response(
            BadgeListSerializer(badges, many=True, context={"request": request}).data
        )

    @extend_schema(
        description=(
            "Snooze a badge. Presets: 4h, 24h, 3d, or custom snooze_until. "
            "The badge stays open in the DB but is hidden from the queue until "
            "snoozed_until expires. Max 2 snoozes per spec."
        ),
        request=BadgeSnoozeSerializer,
        responses={200: BadgeListSerializer, 400: OpenApiResponse(description="Already snoozed max times or resolved")},
    )
    @decorators.action(detail=True, methods=["post"], url_path="snooze")
    def snooze(self, request, pk=None):
        """Snooze a badge or action-item badge. Enforces max 2 snoozes for operational badges."""
        badge = self.get_object()

        ser = BadgeSnoozeSerializer(data=request.data or {})
        ser.is_valid(raise_exception=True)
        duration = ser.validated_data["duration"]
        try:
            until = Badge.compute_snooze_until(
                duration=duration,
                custom_until=ser.validated_data.get("snooze_until"),
            )
        except ValueError as exc:
            return response.Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if isinstance(badge, ActionItemBadge):
            if badge.is_resolved:
                return response.Response(
                    {"error": "Cannot snooze a resolved badge."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            badge.snoozed_until = until
            badge.action_status = "snoozed"
            badge.save(update_fields=["snoozed_until", "action_status", "updated_at"])
            badge.refresh_from_db()
            data = ActionItemBadgeListSerializer(badge, context={"request": request}).data
            data["message"] = f"Badge snoozed until {until.isoformat()}."
            return response.Response(data)

        if badge.is_resolved:
            return response.Response(
                {"error": "Cannot snooze a resolved badge."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if badge.snooze_count >= 2:
            return response.Response(
                {"error": "This badge has been snoozed the maximum number of times (2)."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        badge.snoozed_until = until
        badge.snooze_count = badge.snooze_count + 1
        badge.save(update_fields=["snoozed_until", "snooze_count", "updated_at"])
        badge.refresh_from_db()
        data = BadgeListSerializer(badge, context={"request": request}).data
        data["message"] = f"Badge snoozed until {until.isoformat()}."
        return response.Response(data)

    # -----------------------------------------------------------------------
    # Action Item Badge endpoints (Fireflies + email action items)
    # -----------------------------------------------------------------------

    @extend_schema(
        description="Accept an action item: creates an HRM task assigned to you.",
        request=ActionItemBadgeAcceptSerializer,
        responses={200: ActionItemBadgeListSerializer},
    )
    @decorators.action(detail=True, methods=["post"], url_path="accept")
    def accept(self, request, pk=None):
        badge = self._get_action_item_badge(pk, request)
        if isinstance(badge, response.Response):
            return badge
        badge.accept(creator=request.user)
        badge.refresh_from_db()
        return response.Response(ActionItemBadgeListSerializer(badge).data)

    @extend_schema(
        description="Delegate an action item: creates an HRM task assigned to someone else.",
        request=ActionItemBadgeDelegateSerializer,
        responses={200: ActionItemBadgeListSerializer},
    )
    @decorators.action(detail=True, methods=["post"], url_path="delegate")
    def delegate(self, request, pk=None):
        badge = self._get_action_item_badge(pk, request)
        if isinstance(badge, response.Response):
            return badge

        ser = ActionItemBadgeDelegateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        from user.models import User
        delegate_to = User.objects.filter(
            id=ser.validated_data["delegate_to"], is_active=True
        ).first()
        if not delegate_to:
            return response.Response(
                {"error": "Delegate user not found"}, status=status.HTTP_400_BAD_REQUEST
            )

        badge.delegate(delegate_to)
        badge.refresh_from_db()
        return response.Response(ActionItemBadgeListSerializer(badge).data)

    @extend_schema(
        description="Reject an action item: marks it as not needed.",
        request=ActionItemBadgeRejectSerializer,
        responses={200: ActionItemBadgeListSerializer},
    )
    @decorators.action(detail=True, methods=["post"], url_path="reject")
    def reject(self, request, pk=None):
        badge = self._get_action_item_badge(pk, request)
        if isinstance(badge, response.Response):
            return badge

        ser = ActionItemBadgeRejectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        badge.reject(reason=ser.validated_data.get("reason", ""))
        badge.refresh_from_db()
        return response.Response(ActionItemBadgeListSerializer(badge).data)

    @extend_schema(
        description="Link an action item to an existing HRM task.",
        request=ActionItemBadgeLinkSerializer,
        responses={200: ActionItemBadgeListSerializer},
    )
    @decorators.action(detail=True, methods=["post"], url_path="link")
    def link(self, request, pk=None):
        badge = self._get_action_item_badge(pk, request)
        if isinstance(badge, response.Response):
            return badge

        ser = ActionItemBadgeLinkSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        from project.models import Task
        task = Task.objects.filter(id=ser.validated_data["task_id"]).first()
        if not task:
            return response.Response(
                {"error": "Task not found"}, status=status.HTTP_400_BAD_REQUEST
            )

        badge.link_to_task(task)
        badge.refresh_from_db()
        return response.Response(ActionItemBadgeListSerializer(badge).data)

    @extend_schema(
        description="List ActionItemBadges grouped by meeting.",
        parameters=[
            OpenApiParameter(name="group_by", description="Group by 'meeting'", type=str),
        ],
        responses={200: dict},
    )
    @decorators.action(detail=False, methods=["get"], url_path="action-items")
    def action_items(self, request):
        group_by = request.query_params.get("group_by", "")
        qs = ActionItemBadge.objects.filter(
            Q(owner=request.user) | Q(routed_to=request.user),
            resolved_at__isnull=True,
        ).select_related("source_meeting", "owner").order_by("-created_at")

        if group_by == "meeting":
            meetings_map = {}
            for badge in qs:
                meeting_key = badge.source_meeting_id or 0
                if meeting_key not in meetings_map:
                    meetings_map[meeting_key] = {
                        "meeting_id": badge.source_meeting_id,
                        "meeting_title": (
                            badge.source_meeting.title if badge.source_meeting else "Unknown"
                        ),
                        "meeting_date": (
                            badge.source_meeting.meeting_date.isoformat()
                            if badge.source_meeting and badge.source_meeting.meeting_date
                            else None
                        ),
                        "badges": [],
                    }
                meetings_map[meeting_key]["badges"].append(
                    ActionItemBadgeListSerializer(badge).data
                )

            grouped = sorted(
                meetings_map.values(),
                key=lambda m: m["meeting_date"] or "",
                reverse=True,
            )
            return response.Response({"meetings": grouped, "total": qs.count()})

        serializer = ActionItemBadgeListSerializer(qs, many=True)
        return response.Response({"badges": serializer.data, "total": qs.count()})

    @extend_schema(
        description="Bulk accept all pending action items for a meeting.",
        responses={200: dict},
    )
    @decorators.action(detail=False, methods=["post"], url_path="accept-all")
    def accept_all(self, request):
        meeting_id = request.data.get("meeting_id")
        if not meeting_id:
            return response.Response(
                {"error": "meeting_id is required"}, status=status.HTTP_400_BAD_REQUEST
            )

        badges = ActionItemBadge.objects.filter(
            source_meeting_id=meeting_id,
            action_status="pending",
            resolved_at__isnull=True,
        )

        accepted = 0
        for badge in badges:
            try:
                badge.accept(creator=request.user)
                accepted += 1
            except Exception:
                pass

        return response.Response({"accepted": accepted, "total": badges.count()})

    @extend_schema(
        description="Bulk reject all pending action items for a meeting.",
        responses={200: dict},
    )
    @decorators.action(detail=False, methods=["post"], url_path="dismiss-all")
    def dismiss_all(self, request):
        meeting_id = request.data.get("meeting_id")
        if not meeting_id:
            return response.Response(
                {"error": "meeting_id is required"}, status=status.HTTP_400_BAD_REQUEST
            )

        badges = ActionItemBadge.objects.filter(
            source_meeting_id=meeting_id,
            action_status="pending",
            resolved_at__isnull=True,
        )

        rejected = 0
        for badge in badges:
            try:
                badge.reject(reason="Bulk dismissed")
                rejected += 1
            except Exception:
                pass

        return response.Response({"rejected": rejected, "total": badges.count()})

    def _get_action_item_badge(self, pk, request):
        try:
            badge = ActionItemBadge.objects.get(id=pk)
        except ActionItemBadge.DoesNotExist:
            return response.Response(
                {"error": "Action item badge not found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        if badge.is_resolved:
            return response.Response(
                {"error": "Action item is already resolved"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return badge


# ---------------------------------------------------------------------------
# Client Portal — chip suggestions
# ---------------------------------------------------------------------------


class ClientChipsView(APIView):
    """
    `GET /api/v1/ai-agents/chips/`

    Returns Bravo chat-bar suggestion chips tailored to the caller. CLIENT
    users get persona-aware chips (driven by `services/client_chips.py`).
    Staff users get role-aware chips (driven by `services/staff_chips.py`)
    — Owner/PM/Design/Production/Warehouse/Photography each see different
    starter chips plus dynamic chips for their open badges, overdue tasks,
    and tasks due today.

    Response (CLIENT):
        {
          "persona": "large_structured" | "growing_brand" | "solo_operator" | "hands_off",
          "persona_reason": "short heuristic explanation",
          "chips": [ ... ]
        }

    Response (staff):
        {
          "persona": null,
          "persona_reason": "",
          "role_group": "leadership" | "project_manager" | "design" | ...,
          "chips": [ ... ]
        }
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Bravo chat-bar suggestion chips",
        description=(
            "Return 3-4 suggestion chips for the Bravo chat bar. CLIENT users "
            "receive persona-aware chips (overdue invoices, new proposals). "
            "Staff users receive role-aware chips for their own work — open "
            "badges, overdue tasks, due today, plus role-group defaults."
        ),
    )
    def get(self, request):
        user = request.user

        try:
            limit = int(request.query_params.get("limit", 4))
        except (TypeError, ValueError):
            limit = 4

        if getattr(user, "role", None) == UserRoleChoices.CLIENT:
            from ai_agents.services.client_chips import get_chips as get_client_chips

            payload = get_client_chips(user, limit=limit)
        else:
            from ai_agents.services.staff_chips import get_chips as get_staff_chips

            payload = get_staff_chips(user, limit=limit)

        return response.Response(payload)


# ---------------------------------------------------------------------------
# Client Portal — drawer bridge (Phase 3)
# ---------------------------------------------------------------------------


class SessionSystemMessageView(APIView):
    """
    `POST /api/v1/ai-agents/sessions/{session_id}/system-message/`

    Drawer bridge. When the CLIENT portal does something outside the chat
    surface — approves a design in a drawer, pays an invoice, downloads a
    brief — the frontend calls this endpoint so the action is appended to
    the conversation history as a `role=system` message. The Bravo thread
    becomes the activity log.

    Request body:
        {
          "content": "You approved the V2 mockup.",   # prose shown in chat
          "kind":    "approval_recorded",              # optional analytics tag
          "metadata": {"project_id": 42, "drawer": "design"}  # optional
        }

    Guardrails:
        - CLIENT callers can only post into sessions they own.
        - Staff callers can post into any session (for back-office actions).
        - `content` is required and length-capped to 500 chars.
    """

    permission_classes = [IsAuthenticated]

    MAX_CONTENT_CHARS = 500
    ALLOWED_KINDS = {
        "approval_recorded",
        "approval_rejected",
        "invoice_paid",
        "file_downloaded",
        "feedback_submitted",
        "reorder_submitted",
        "export_generated",
        "other",
    }

    @extend_schema(
        summary="Post a drawer-action confirmation into the Bravo thread",
        description=(
            "Writes a role=system message into the given BusinessSession so "
            "drawer actions (approve design, pay invoice, download brief) "
            "appear in the conversation activity log."
        ),
    )
    def post(self, request, session_id: str):
        user = request.user
        content = (request.data.get("content") or "").strip()
        kind = (request.data.get("kind") or "other").strip()
        metadata = request.data.get("metadata") or {}

        if not content:
            return response.Response(
                {"error": "content is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(content) > self.MAX_CONTENT_CHARS:
            return response.Response(
                {"error": f"content exceeds {self.MAX_CONTENT_CHARS} chars"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if kind not in self.ALLOWED_KINDS:
            kind = "other"
        if not isinstance(metadata, dict):
            return response.Response(
                {"error": "metadata must be an object"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        session = BusinessSession.objects.filter(session_id=session_id, user=user).first()
        if session is None:
            return response.Response(
                {"error": "Session not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        from ai_agents.session.business_manager import BusinessSessionManager

        mgr = BusinessSessionManager(session_id=session.session_id)
        mgr.get_or_create_session(user=user)

        msg = mgr.save_message(
            role=BusinessMessage.Role.SYSTEM,
            content=content,
            agent_name="drawer",
            metadata={"kind": kind, **metadata},
        )

        return response.Response(
            {
                "success": True,
                "message_id": msg.id,
                "sequence_number": msg.sequence_number,
                "kind": kind,
            },
            status=status.HTTP_201_CREATED,
        )


# =============================================================================
# Audit Dashboard Views
# =============================================================================

TOP_CLIENTS = {"hb", "msb", "mshb", "desert sky"}


def _is_audit_triage_user(user):
    from django.conf import settings

    triage_email = getattr(settings, "AUDIT_TRIAGE_USER_EMAIL", "")
    return bool(triage_email and user.email.lower() == triage_email.lower())


class IsAuditDashboardUser(BasePermission):
    """Limit the management dashboard to Bose and read-only viewer Andy."""

    def has_permission(self, request, view):
        from django.conf import settings

        if not request.user or not request.user.is_authenticated:
            return False
        allowed_emails = {
            email.lower()
            for email in (
                getattr(settings, "AUDIT_TRIAGE_USER_EMAIL", ""),
                getattr(settings, "AUDIT_ESCALATION_USER_EMAIL", ""),
            )
            if email
        }
        return request.user.email.lower() in allowed_emails


class AuditDomainSummaryView(APIView):
    """GET /api/v1/ai-agents/audit/domains/summary/

    Returns stats per domain: last scan, issues found, resolved, outstanding, forwarded.
    """

    permission_classes = [IsAuditDashboardUser]

    def get(self, request):
        from ai_agents.services.audit_rules import get_all_domains, get_domain_label
        from ai_agents.models import AuditScanRecord

        domains = get_all_domains()
        results = []

        for domain in domains:
            last_scan = AuditScanRecord.objects.filter(
                domain=domain,
            ).order_by("-created_at").first()

            domain_outstanding = self._count_domain_badges(domain, resolved=False)
            domain_forwarded = self._count_domain_badges(domain, resolved=False, forwarded_only=True)
            domain_resolved = self._count_domain_badges(domain, resolved=True)

            results.append({
                "domain": domain,
                "label": get_domain_label(domain),
                "last_scan_at": str(last_scan.started_at) if last_scan and last_scan.started_at else None,
                "last_scan_status": last_scan.status if last_scan else None,
                "issues_found_last_scan": last_scan.badges_created if last_scan else 0,
                "issues_resolved_cumulative": domain_resolved,
                "issues_outstanding": domain_outstanding,
                "issues_forwarded": domain_forwarded,
            })

        return response.Response({"domains": results})

    def _count_domain_badges(self, domain, resolved=False, forwarded_only=False):
        fragment = self._domain_to_rule_fragment(domain)
        qs = Badge.objects.filter(rule_key__startswith="audit_")
        if resolved:
            qs = qs.filter(resolved_at__isnull=False)
        else:
            qs = qs.filter(resolved_at__isnull=True)
        if forwarded_only:
            qs = qs.filter(resolution_data__action="forwarded")
        if fragment:
            q_filters = Q()
            for kw in fragment.split("|"):
                q_filters |= Q(rule_key__startswith=kw)
            qs = qs.filter(q_filters)
        return qs.count()

    @staticmethod
    def _domain_to_rule_fragment(domain):
        mapping = {
            "tasks_and_time": "audit_zero_time|audit_runaway|audit_stale_in_progress|audit_completed_open|audit_duplicate_task|audit_vague_task|audit_unassigned_vertical|audit_timer_overlap",
            "projects": "audit_missing_billing_type|audit_missing_dates|audit_stale_project|audit_project_no_tasks|audit_missing_work_type|audit_wrong_client",
            "invoices_and_billing": "audit_invoice|audit_orphan_invoice",
            "orders_and_pos": "audit_po",
            "clients": "audit_client",
            "vendors": "audit_vendor",
        }
        return mapping.get(domain, "")


class AuditBurndownView(APIView):
    """GET /api/v1/ai-agents/audit/burndown/?from=YYYY-MM-DD&to=YYYY-MM-DD"""

    permission_classes = [IsAuditDashboardUser]

    def get(self, request):
        from datetime import date, timedelta

        from_str = request.query_params.get("from")
        to_str = request.query_params.get("to")
        try:
            start = date.fromisoformat(from_str) if from_str else date.today() - timedelta(days=90)
            end = date.fromisoformat(to_str) if to_str else date.today()
        except (ValueError, TypeError):
            return response.Response(
                {"error": "Invalid date format. Use YYYY-MM-DD."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        badges = Badge.objects.filter(
            rule_key__startswith="audit_",
        ).values("created_at", "resolved_at").order_by("created_at")

        dates = {}
        current = start
        while current <= end:
            dates[current.isoformat()] = {"found": 0, "resolved": 0}
            current += timedelta(days=1)

        cum_found = 0
        cum_resolved = 0

        for b in badges:
            c_date = b["created_at"].date() if b["created_at"] else end
            r_date = b["resolved_at"].date() if b["resolved_at"] else None

            date_key = max(start, c_date).isoformat()
            if date_key in dates:
                cum_found += 1
                dates[date_key]["found"] = cum_found

            if r_date and r_date >= start and r_date.isoformat() in dates:
                cum_resolved += 1
                dates[r_date.isoformat()]["resolved"] = cum_resolved

        last_found = 0
        last_resolved = 0
        series_data = []
        for d in sorted(dates.keys()):
            if dates[d]["found"] > 0:
                last_found = dates[d]["found"]
            else:
                dates[d]["found"] = last_found
            if dates[d]["resolved"] > 0:
                last_resolved = dates[d]["resolved"]
            else:
                dates[d]["resolved"] = last_resolved
            series_data.append({
                "date": d,
                "found": dates[d]["found"],
                "resolved": dates[d]["resolved"],
                "outstanding": max(0, dates[d]["found"] - dates[d]["resolved"]),
            })

        return response.Response({"series": series_data})


def _audit_badge_priority_sort_key(badge):
    parent = badge.parent_object
    tier = 99
    client_name = ""

    if parent:
        parent_status = str(getattr(parent, "status", "")).lower()
        project_status = parent_status
        if hasattr(parent, "project") and parent.project:
            project_status = str(getattr(parent.project, "status", "")).lower()

        active_statuses = {
            "pending", "owner_approved", "in_progress", "on_hold",
            "review", "revision", "approved",
        }
        if project_status in active_statuses:
            tier = 1
        elif project_status in ("completed", "billed", "paid", "billable"):
            tier = 2
        elif project_status in ("archived",):
            tier = 3

        client = getattr(parent, "client", None)
        if client:
            client_name = (getattr(client, "name", "") or "").lower()

    tier_boost = 0
    for tc in TOP_CLIENTS:
        if tc in client_name or tc in str(getattr(parent, "name", "")).lower():
            tier_boost = -0.5
            break

    is_severe = any(
        kw in (badge.rule_key or "")
        for kw in ("zero_time", "billing", "invoice", "runaway", "overlap")
    )
    severity = 0 if is_severe else 1
    age_key = badge.created_at.timestamp() if badge.created_at else 0
    return (tier + tier_boost, severity, age_key)


class AuditBadgeListView(BaseListView):
    """GET /api/v1/ai-agents/audit/badges/

    Filters: owner_id, domain, status
    Sorted by priority: active → closed → archived, top clients first.
    """

    permission_classes = [IsAuditDashboardUser]
    serializer_class = AuditBadgeSerializer

    def _filtered_badges_queryset(self):
        owner_id_param = self.request.query_params.get("owner_id")
        domain = self.request.query_params.get("domain")
        status_filter = self.request.query_params.get("status", "open")

        qs = Badge.objects.filter(
            rule_key__startswith="audit_",
        ).select_related("owner", "content_type", "escalated_to").prefetch_related(
            "routed_to",
        )

        if not _is_audit_triage_user(self.request.user):
            qs = qs.filter(
                Q(owner=self.request.user)
                | Q(routed_to=self.request.user)
                | Q(escalated_to=self.request.user)
            ).distinct()

        if owner_id_param not in (None, ""):
            try:
                owner_id = int(owner_id_param)
            except (TypeError, ValueError):
                return None, response.Response(
                    {"error": "owner_id must be an integer"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            qs = qs.filter(
                Q(owner_id=owner_id) | Q(routed_to__id=owner_id)
            ).distinct()

        if domain:
            fragment = AuditDomainSummaryView._domain_to_rule_fragment(domain)
            if fragment:
                q_filters = Q()
                for kw in fragment.split("|"):
                    q_filters |= Q(rule_key__startswith=kw)
                qs = qs.filter(q_filters)

        if status_filter == "open":
            qs = qs.filter(resolved_at__isnull=True)
        elif status_filter == "resolved":
            qs = qs.filter(resolved_at__isnull=False)

        return qs, None

    def list(self, request, *args, **kwargs):
        qs, error_response = self._filtered_badges_queryset()
        if error_response is not None:
            return error_response

        badges = list(qs)
        badges.sort(key=_audit_badge_priority_sort_key)

        page = self.paginate_queryset(badges)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(badges, many=True)
        return response.Response(serializer.data)


class AuditScanTriggerView(APIView):
    """POST /api/v1/ai-agents/audit/domains/{domain}/scan/

    Domain can be one of the 6 real audit domains, or 'all' (which launches
    individual scans for every domain, each with its own AuditScanRecord).

    When domain='all', the response includes ``scan_ids`` (plural) — an object
    keyed by domain key, each mapping to its own AuditScanRecord.pk.  The
    frontend polls ``/audit/scans/{scan_id}/progress/`` per domain.
    """

    permission_classes = [IsAuditDashboardUser]

    def post(self, request, domain=None):
        if not _is_audit_triage_user(request.user):
            return response.Response(
                {"error": "Only the configured audit triage user can run scans."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if domain is None:
            domain = request.data.get("domain", "")
        incremental_param = request.data.get("incremental", False)

        from ai_agents.tasks import run_audit_scan_task
        from ai_agents.models import AuditScanRecord
        from ai_agents.services.audit_rules import get_all_domains

        valid_domains = set(get_all_domains())
        if domain and domain not in valid_domains and domain not in ("", "all"):
            return response.Response(
                {"error": f"Invalid domain: {domain}. Valid: {sorted(valid_domains)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ── "all" — launch per-domain scans ────────────────────────
        if domain in (None, "", "all"):
            scan_ids = {}
            scan_record_ids = []
            for d in sorted(valid_domains):
                record = AuditScanRecord.objects.create(
                    domain=d,
                    status="pending",
                    is_initial=not incremental_param,
                )
                scan_ids[d] = record.pk
                scan_record_ids.append(record.pk)

            task_result = run_audit_scan_task.delay(
                domain=None,
                incremental=incremental_param,
                scan_record_ids=scan_record_ids,
            )
            # Store the celery_task_id on every record
            AuditScanRecord.objects.filter(
                pk__in=scan_record_ids,
            ).update(celery_task_id=task_result.id)

            return response.Response({
                "scan_ids": scan_ids,
                "celery_task_id": task_result.id,
                "status": "started",
                "domain": "all",
                "incremental": incremental_param,
            })

        # ── Single domain ──────────────────────────────────────────
        record = AuditScanRecord.objects.create(
            domain=domain,
            status="pending",
            is_initial=not incremental_param,
        )

        task_result = run_audit_scan_task.delay(
            domain=domain, incremental=incremental_param, scan_record_ids=[record.pk],
        )
        record.celery_task_id = task_result.id
        record.save(update_fields=["celery_task_id"])

        return response.Response({
            "scan_id": record.pk,
            "celery_task_id": task_result.id,
            "status": "started",
            "domain": domain,
            "incremental": incremental_param,
        })


class AuditScanProgressView(APIView):
    """GET /api/v1/ai-agents/audit/scans/{scan_id}/progress/"""

    permission_classes = [IsAuditDashboardUser]

    def get(self, request, scan_id=None):
        from ai_agents.models import AuditScanRecord

        try:
            record = AuditScanRecord.objects.get(pk=scan_id)
        except (AuditScanRecord.DoesNotExist, ValueError):
            record = AuditScanRecord.objects.filter(celery_task_id=str(scan_id)).first()
            if record is None:
                return response.Response(
                    {"error": f"Scan {scan_id} not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

        percentage = 0
        estimated_time_remaining = None
        if record.total_objects_evaluated > 0:
            percentage = round(
                (record.current_progress / record.total_objects_evaluated) * 100, 1,
            )
        if (
            record.status == "running"
            and record.started_at
            and record.current_progress > 0
            and record.total_objects_evaluated > record.current_progress
        ):
            elapsed_seconds = max(
                (timezone.now() - record.started_at).total_seconds(),
                0,
            )
            seconds_per_object = elapsed_seconds / record.current_progress
            estimated_time_remaining = round(
                seconds_per_object
                * (record.total_objects_evaluated - record.current_progress)
            )

        return response.Response({
            "scan_id": record.pk,
            "domain": record.domain,
            "status": record.status,
            "current_progress": record.current_progress,
            "total_objects_evaluated": record.total_objects_evaluated,
            "percentage": min(percentage, 100),
            "estimated_time_remaining": estimated_time_remaining,
            "badges_created": record.badges_created,
            "badges_skipped": record.badges_skipped,
            "started_at": str(record.started_at) if record.started_at else None,
            "completed_at": str(record.completed_at) if record.completed_at else None,
            "error_message": record.error_message,
        })


class TimeReviewView(APIView):
    """GET /api/v1/ai-agents/time-review/

    Visiting this endpoint auto-resolves the caller's open weekly time
    review badge (Badge-2) and returns a lightweight week summary.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from ai_agents.services.time_review import (
            auto_resolve_time_review_for_user,
            current_week_monday,
            user_week_minutes,
        )

        user = request.user
        resolved = auto_resolve_time_review_for_user(
            user,
            method="human",
            note="time review page visited",
        )
        return response.Response({
            "week_start": str(current_week_monday()),
            "minutes_logged": user_week_minutes(user),
            "badges_resolved": resolved,
            "navigate_to": "/time-tracker",
        })


# ---------------------------------------------------------------------------
# WorkflowDraft — Throttle B18 soft thumbs-up
# ---------------------------------------------------------------------------


WORKFLOW_DRAFT_ROLES = [
    UserRoleChoices.OWNER,
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.PROJECT_MANAGER,
]


class WorkflowDraftViewSet(BaseModelViewSet):
    """
    Soft thumbs-up lifecycle for Bravo task-planning drafts.

    Endpoints:
      GET  /workflow-drafts/{id}/         — Draft detail (payload + audit)
      POST /workflow-drafts/{id}/approve/ — PM soft-approve (no Tasks yet)
      POST /workflow-drafts/{id}/commit/  — Bulk-create Tasks → OWNER_COMMITTED
    """

    serializer_class = WorkflowDraftListSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]
    action_serializers = {
        "retrieve": WorkflowDraftDetailSerializer,
        "commit": WorkflowDraftCommitSerializer,
    }

    def get_queryset(self):
        return (
            WorkflowDraft.objects.select_related(
                "session",
                "session__user",
                "pm_approved_by",
                "owner_committed_by",
            )
            .filter(workflow_type="task_planning")
            .order_by("-updated_at")
        )

    def _deny_if_unauthorized(self, request):
        if request.user.role not in WORKFLOW_DRAFT_ROLES:
            return response.Response(
                {"detail": "Only owners and project managers can manage workflow drafts."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return None

    @extend_schema(
        summary="PM soft-approve a workflow draft",
        description=(
            "Marks the draft as `pm_approved` and stamps `pm_approved_by` / "
            "`pm_approved_at`. Does not create Task rows."
        ),
        request=None,
        responses={200: dict},
    )
    @decorators.action(detail=True, methods=["post"], url_path="approve")
    def approve(self, request, pk=None):
        denied = self._deny_if_unauthorized(request)
        if denied:
            return denied

        from ai_agents.services.task_planner import approve_draft_plan

        result = approve_draft_plan(int(pk), user=request.user)
        if result.get("error"):
            return response.Response(result, status=status.HTTP_400_BAD_REQUEST)
        return response.Response(result, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Owner-commit a workflow draft (bulk Task create)",
        description=(
            "Creates all pending Tasks from `draft_payload.tasks` in dependency "
            "order, then sets status to `owner_committed`."
        ),
        request=WorkflowDraftCommitSerializer,
        responses={200: dict},
    )
    @decorators.action(detail=True, methods=["post"], url_path="commit")
    def commit(self, request, pk=None):
        denied = self._deny_if_unauthorized(request)
        if denied:
            return denied

        serializer = WorkflowDraftCommitSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)

        from ai_agents.services.task_planner import commit_draft_plan

        result = commit_draft_plan(
            int(pk),
            user=request.user,
            edited_tasks=serializer.validated_data.get("edited_tasks") or [],
        )
        if result.get("error"):
            return response.Response(result, status=status.HTTP_400_BAD_REQUEST)
        return response.Response(result, status=status.HTTP_200_OK)
