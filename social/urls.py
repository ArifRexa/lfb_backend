"""
apps/social/urls.py

URL routing for the social app.

Internal (staff) + portal (client-facing). Wire into root urls.py:

    path('api/social/', include('social.urls_internal')),
    path('api/portal/', include('social.urls_portal')),
"""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from social.views import (
    concepts,
    content,
    design_briefs,
    performance,
    portal,
    shoots,
    social_accounts,
)

app_name = "social"

# === Internal URL patterns ===

router = DefaultRouter()
router.register(r"concepts", concepts.ConceptViewSet, basename="concept")
router.register(r"batches", concepts.ConceptBatchViewSet, basename="batch")
router.register(r"shoots", shoots.ShootViewSet, basename="shoot")
router.register(r"content-items", content.ContentItemViewSet, basename="content-item")
router.register(
    r"date_change_requests", content.DateChangeRequestViewSet, basename="dcr"
)
router.register(
    r"design-briefs", design_briefs.StaticDesignBriefViewSet, basename="brief"
)

router.register(
    r"shoot-checklist-items",
    shoots.ShootChecklistItemViewSet,
    basename="shoot-checklist-item",
)

router.register(
    r"social-accounts",
    social_accounts.SocialAccountsViewSet,
    basename="social-accounts",
)

# urlpatterns = router.urls
urlpatterns = [
    *router.urls,
    path('performance/summary/', performance.client_summary, name='performance-summary'),
    path('performance/portfolio/', performance.portfolio_summary, name='performance-portfolio'),
    path('performance/ads/', performance.ads_performance, name='performance-ads'),
]


# === Portal (client-facing) URL patterns ===
#
# Mount these wherever the F-workstream portal routes live, for example:
#     path("api/portal/", include(("social.urls", "social_portal"), namespace="social_portal")),
# and then use `urlpatterns_portal` as the include source if separation is
# desired. For now they share the same module; the prefix lives at mount time.

urlpatterns_portal = [
    path(
        "social_accounts/",
        portal.portal_social_accounts_list,
        name="portal-social-accounts-list",
    ),
    path(
        "social_accounts/connect/",
        portal.portal_social_accounts_connect,
        name="portal-social-accounts-connect",
    ),
    path(
        "social_accounts/select/",
        portal.portal_social_accounts_select,
        name="portal-social-accounts-select",
    ),
    path(
        "social_accounts/<str:provider>/<int:account_id>/",
        portal.portal_social_accounts_disconnect,
        name="portal-social-accounts-disconnect",
    ),
]

urlpatterns_internal = [
    path('', include(router.urls)),

    # Nested shoot checklist
    path(
        'shoots/<int:shoot_id>/checklist/',
        shoots.ShootChecklistItemViewSet.as_view({'get': 'list'}),
        name='shoot-checklist',
    ),
    path(
        'shoots/<int:shoot_id>/checklist/<int:pk>/',
        shoots.ShootChecklistItemViewSet.as_view({'patch': 'partial_update'}),
        name='shoot-checklist-detail',
    ),

    # Performance
    path('performance/summary/', performance.client_summary, name='performance-summary'),
    path('performance/portfolio/', performance.portfolio_summary, name='performance-portfolio'),
    path('performance/ads/', performance.ads_performance, name='performance-ads'),
]


# # === Portal (client-facing) URL patterns ===

# urlpatterns_portal = [
#     # S1
#     path('concepts/', portal.concepts_pending, name='portal-concepts'),
#     path('concepts/<int:concept_id>/decide/', portal.concept_decide, name='portal-concept-decide'),
#     path('concepts/dealers_choice/', portal.concepts_dealers_choice, name='portal-dealers-choice'),

#     # S2
#     path('shoots/upcoming/', portal.shoots_upcoming, name='portal-shoots-upcoming'),
#     path('shoots/<int:shoot_id>/checklist/<int:item_id>/complete/', portal.shoot_checklist_complete, name='portal-checklist-complete'),
#     path('shoots/<int:shoot_id>/docusign_callback/', portal.docusign_callback, name='portal-docusign-callback'),

#     # S3
#     path('content_calendar/', portal.content_calendar, name='portal-calendar'),
#     path('date_change_requests/', portal.date_change_request_create, name='portal-dcr-create'),

#     # S4
#     path('performance/dashboard/', portal.performance_dashboard, name='portal-performance'),

#     # S5
#     path('content_library/', portal.content_library, name='portal-library'),
#     path('content_library/use_idea/', portal.content_library_use_idea, name='portal-library-use'),
# ]
