from django.urls import include, path
from rest_framework.routers import DefaultRouter

from preference.views import MenuPreferenceViewSet

app_name = "preference"

router = DefaultRouter()
router.register(r"menu-preferences", MenuPreferenceViewSet, basename="menu-preference")

urlpatterns = [
    path("", include(router.urls)),
]
