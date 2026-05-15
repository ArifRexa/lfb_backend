from rest_framework.routers import DefaultRouter

from quoting.views import PublicProposalViewSet

app_name = "quoting_public"

router = DefaultRouter()
router.register(r"", PublicProposalViewSet, basename="public-proposal")

urlpatterns = router.urls
