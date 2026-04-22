from app.utils.views import BaseModelViewSet
from preference.models import UserPreference
from preference.serializers.userPreferenceConfig import UserPreferenceConfigSerializer

from rest_framework import decorators, response, status
from rest_framework.parsers import FormParser, JSONParser


class UserPreferenceViewSet(BaseModelViewSet):
    queryset = UserPreference.objects.all()
    serializer_class = UserPreferenceConfigSerializer
    parser_classes = [JSONParser, FormParser]

    @decorators.action(
        methods=["get", "patch", "put"],
        detail=False,
        url_path="me",
        url_name="me",
    )
    def me(self, request, *args, **kwargs):
        preference, _ = UserPreference.objects.get_or_create(user=request.user)

        if request.method == "GET":
            serializer = self.get_serializer(preference)
            return response.Response(serializer.data)

        partial = request.method == "PATCH"
        serializer = self.get_serializer(
            preference,
            data=request.data,
            partial=partial,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save(user=request.user)
        return response.Response(serializer.data, status=status.HTTP_200_OK)
