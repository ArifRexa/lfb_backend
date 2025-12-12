from django.contrib.auth import get_user_model
from rest_framework import decorators, mixins, viewsets
from rest_framework.authentication import TokenAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from app.utils.views import BaseListView, BaseModelViewSet
from client.filters import BrandKitFilterSet, OrderFilterSet
from client.models import BrandKit, Order
from client.serializers import (
    BrandKitPublicSerializer,
    BrandKitSerializer,
    OrderSerializer,
)


User = get_user_model()


class BrandKitViewSet(BaseModelViewSet):
    serializer_class = BrandKitSerializer
    queryset = BrandKit.objects.all()
    filterset_class = BrandKitFilterSet
    authentication_classes = [TokenAuthentication, JWTAuthentication]


class OrderViewSet(BaseModelViewSet):
    serializer_class = OrderSerializer
    queryset = (
        Order.objects.select_related("client")
        .prefetch_related("staffs", "items", "items__product")
        .all()
    )
    filterset_class = OrderFilterSet
