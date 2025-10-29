from rest_framework.routers import DefaultRouter

from client.views import (
    BrandKitViewSet,
)

app_name = "client"

router = DefaultRouter()
router.register(r"brand-kits", BrandKitViewSet)


urlpatterns = router.urls
