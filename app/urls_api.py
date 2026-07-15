from django.urls import include, re_path

from app.search import GlobalSearchView

urlpatterns = [
    re_path(r"^v1/search/$", GlobalSearchView.as_view(), name="global-search"),
    re_path(r"^v1/user/", include("user.urls", namespace="v1:users")),
    re_path(r"^v1/library/", include("library.urls", namespace="v1:library")),
    re_path(r"^v1/learning/", include("learning.urls", namespace="v1:learning")),
    re_path(
        r"^v1/preference/",
        include("preference.urls", namespace="v1:preference"),
    ),
    re_path(r"v1/project/", include("project.urls", namespace="v1:project")),
    re_path(
        r"v1/notification/", include("notification.urls", namespace="v1:notification")
    ),
    re_path(
        r"v1/integration/", include("integration.urls", namespace="v1:integration")
    ),
    re_path(r"v1/client/", include("client.urls", namespace="v1:client")),
    re_path(
        r"v1/purchase-order/",
        include("purchase_order.urls", namespace="v1:purchase_order"),
    ),
    re_path(
        r"v1/inventory/",
        include("inventory.urls", namespace="v1:inventory"),
    ),
    re_path(
        r"v1/ai-agents/",
        include("ai_agents.urls", namespace="v1:ai_agents"),
    ),
    re_path(
        r"v1/billing/",
        include("billing.urls", namespace="v1:billing"),
    ),
    re_path(
        r"v1/quoting/",
        include("quoting.urls", namespace="v1:quoting"),
    ),
    re_path(
        r"v1/social/",
        include("social.urls", namespace="v1:social"),
    ),
    re_path(
        r"v1/activity-log/",
        include("activity_log.urls", namespace="v1:activity_log"),
    ),
    re_path(
        r"v1/report/",
        include("report.urls", namespace="v1:report"),
    ),
]
