from rest_framework.routers import DefaultRouter

from client.views import (
    BrandKitPublicViewSet,
    BrandKitViewSet,
    ClientProfilePublicViewSet,
)

app_name = "client"

router = DefaultRouter()
router.register(r"brand-kits", BrandKitViewSet)

# Public API routes (require API key)
router.register(r"public/clients", ClientProfilePublicViewSet, basename="public-clients")
router.register(
    r"public/brand-kits", BrandKitPublicViewSet, basename="public-brand-kits"
)

urlpatterns = router.urls
