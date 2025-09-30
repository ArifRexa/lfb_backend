from rest_framework.routers import DefaultRouter

from library.views import DesignAssetViewSet, AssetViewSet

app_name = "library"

router = DefaultRouter()

router.register("assets", AssetViewSet, basename="assets")
router.register("design-assets", DesignAssetViewSet, basename="design_assets")

urlpatterns = router.urls
