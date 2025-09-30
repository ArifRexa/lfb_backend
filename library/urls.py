from rest_framework.routers import DefaultRouter

from library.views import DesignAssetViewSet

app_name = "library"

router = DefaultRouter()

router.register("design-assets", DesignAssetViewSet, basename="design_assets")

urlpatterns = router.urls
