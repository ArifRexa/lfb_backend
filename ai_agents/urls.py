"""
AI Agents URL Configuration

Routes for chat session management.
"""
from django.urls import path
from rest_framework.routers import DefaultRouter

from ai_agents.views import (
    BadgeViewSet,
    BusinessSessionViewSet,
    ChatSessionViewSet,
    ClientChipsView,
    SessionSystemMessageView,
    AuditBadgeListView,
    AuditBurndownView,
    AuditDomainSummaryView,
    AuditScanProgressView,
    AuditScanTriggerView,
    TimeReviewView,
    WorkflowDraftViewSet,
)
from ai_agents.views_fireflies_context import (
    FirefliesContextAttachLinkView,
    FirefliesContextDismissView,
    FirefliesContextInjectionApplyView,
    FirefliesContextInjectionDetailView,
    FirefliesContextInjectionExtractView,
    FirefliesContextInjectionListView,
    FirefliesContextInjectionRematchView,
    FirefliesContextInjectionRetainView,
    FirefliesContextInjectionScopeView,
    FirefliesContextLibraryListView,
    FirefliesContextLibrarySearchView,
    FirefliesContextSuggestionsView,
    FirefliesContextUploadMarkdownView,
)


app_name = "ai_agents"

router = DefaultRouter()

# Chat session management endpoints
router.register("chat-sessions", ChatSessionViewSet, basename="chat-session")

# Business assistant session endpoints
router.register("business-sessions", BusinessSessionViewSet, basename="business-session")

# Badge system endpoints
router.register("badges", BadgeViewSet, basename="badge")

# Throttle B18 — soft thumbs-up workflow drafts
router.register("workflow-drafts", WorkflowDraftViewSet, basename="workflow-draft")

urlpatterns = router.urls + [
    # Preserve the underscore spelling published in the audit API contract
    # while keeping the router's existing hyphenated endpoint compatible.
    path(
        "badges/<str:pk>/apply_option/",
        BadgeViewSet.as_view({"post": "apply_option"}),
        name="badge-apply-option-underscore",
    ),
    path(
        "time-review/",
        TimeReviewView.as_view(),
        name="time-review",
    ),
    # Client portal Bravo chip suggestions
    path("chips/", ClientChipsView.as_view(), name="client-chips"),
    # Drawer bridge — frontend posts drawer actions into the Bravo thread
    path(
        "sessions/<str:session_id>/system-message/",
        SessionSystemMessageView.as_view(),
        name="session-system-message",
    ),
    # Audit dashboard
    path("audit/domains/summary/", AuditDomainSummaryView.as_view(), name="audit-domain-summary"),
    path("audit/domains/<str:domain>/scan/", AuditScanTriggerView.as_view(), name="audit-scan-trigger"),
    path("audit/scans/<str:scan_id>/progress/", AuditScanProgressView.as_view(), name="audit-scan-progress"),
    path("audit/burndown/", AuditBurndownView.as_view(), name="audit-burndown"),
    path("audit/badges/", AuditBadgeListView.as_view(), name="audit-badges"),
    path(
        "fireflies-context/suggestions/",
        FirefliesContextSuggestionsView.as_view(),
        name="fireflies-context-suggestions",
    ),
    path(
        "fireflies-context/attach-link/",
        FirefliesContextAttachLinkView.as_view(),
        name="fireflies-context-attach-link",
    ),
    path(
        "fireflies-context/dismiss/",
        FirefliesContextDismissView.as_view(),
        name="fireflies-context-dismiss",
    ),
    path(
        "fireflies-context/upload-markdown/",
        FirefliesContextUploadMarkdownView.as_view(),
        name="fireflies-context-upload-markdown",
    ),
    path(
        "fireflies-context/injections/",
        FirefliesContextInjectionListView.as_view(),
        name="fireflies-context-injections-list",
    ),
    path(
        "fireflies-context/injections/<int:injection_id>/",
        FirefliesContextInjectionDetailView.as_view(),
        name="fireflies-context-injection-detail",
    ),
    path(
        "fireflies-context/injections/<int:injection_id>/extract/",
        FirefliesContextInjectionExtractView.as_view(),
        name="fireflies-context-injection-extract",
    ),
    path(
        "fireflies-context/injections/<int:injection_id>/scope/",
        FirefliesContextInjectionScopeView.as_view(),
        name="fireflies-context-injection-scope",
    ),
    path(
        "fireflies-context/injections/<int:injection_id>/rematch/",
        FirefliesContextInjectionRematchView.as_view(),
        name="fireflies-context-injection-rematch",
    ),
    path(
        "fireflies-context/injections/<int:injection_id>/apply/",
        FirefliesContextInjectionApplyView.as_view(),
        name="fireflies-context-injection-apply",
    ),
    path(
        "fireflies-context/injections/<int:injection_id>/retain/",
        FirefliesContextInjectionRetainView.as_view(),
        name="fireflies-context-injection-retain",
    ),
    path(
        "fireflies-context/library/",
        FirefliesContextLibraryListView.as_view(),
        name="fireflies-context-library-list",
    ),
    path(
        "fireflies-context/library/search/",
        FirefliesContextLibrarySearchView.as_view(),
        name="fireflies-context-library-search",
    ),
]
