from django.urls import path, include
from user.views import UserViewSet
from user.views.address import AddressViewSet
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)
from rest_framework import routers
from user.views.auth import AuthViewSet

router = routers.SimpleRouter()
router.register(r"users", UserViewSet)
router.register(r"addresses", AddressViewSet)
router.register(r"auth", AuthViewSet, basename="auth")
# router.register(r"teams", TeamViewSet, basename="team")

app_name = "user"
urlpatterns = [
    path("", include(router.urls)),
    path(
        "auth/token/",
        TokenObtainPairView.as_view(
            permission_classes=[],
            authentication_classes=[],
        ),
        name="token_obtain_pair",
    ),
    path(
        "auth/token/refresh/",
        TokenRefreshView.as_view(),
        name="token_refresh",
    ),
]
