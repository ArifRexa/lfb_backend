from django.contrib.auth import get_user_model
from rest_framework import decorators, mixins, viewsets
from rest_framework.authentication import TokenAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from app.utils.views import BaseListView, BaseModelViewSet
from client.filters import BrandKitFilterSet
from client.models import BrandKit
from client.serializers import (
    BrandKitPublicSerializer,
    BrandKitSerializer,
)


User = get_user_model()


class BrandKitViewSet(BaseModelViewSet):
    serializer_class = BrandKitSerializer
    queryset = BrandKit.objects.all()
    filterset_class = BrandKitFilterSet
    authentication_classes = [TokenAuthentication, JWTAuthentication]
