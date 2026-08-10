from app.utils.views import BaseModelViewSet
from client.models import clientShopRole
from client.serializers import ClientShopRoleSerializer


class ClientShopRoleViewSet(BaseModelViewSet):
    queryset = clientShopRole.objects.all()
    serializer_class = ClientShopRoleSerializer
    ordering = ["-id"]
    search_fields = ["role"]
