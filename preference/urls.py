from django.urls import include, path
from rest_framework.routers import DefaultRouter

from preference.views import UserPreferenceViewSet

app_name = "preference"

router = DefaultRouter()
router.register(r"user-preferences", UserPreferenceViewSet, basename="user-preference")

urlpatterns = [
    path("", include(router.urls)),
]
