from app.utils.views import BaseModelViewSet
from client.models import clientAdditionalRole
from client.serializers import ClientAdditionalRoleSerializer


class ClientAdditionalRoleViewSet(BaseModelViewSet):
    queryset = clientAdditionalRole.objects.all()
    serializer_class = ClientAdditionalRoleSerializer
    ordering = ["-id"]
    search_fields = ["role"]
