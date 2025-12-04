from rest_framework.routers import DefaultRouter

from inventory.views import ProductViewSet

app_name = "inventory"

router = DefaultRouter()

router.register("products", ProductViewSet, basename="product")

urlpatterns = router.urls
