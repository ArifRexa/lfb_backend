from django.shortcuts import get_object_or_404
from rest_framework import decorators, response, status
from rest_framework.parsers import FormParser, JSONParser

from app.utils.views import BaseModelViewSet
from preference.models import UserPreference
from preference.serializers.userPreferenceConfig import UserPreferenceConfigSerializer
from user.models import User


class UserPreferenceViewSet(BaseModelViewSet):
    queryset = UserPreference.objects.all()
    serializer_class = UserPreferenceConfigSerializer
    parser_classes = [JSONParser, FormParser]

    @decorators.action(
        methods=["get", "patch", "put"],
        detail=False,
        url_path=r"me(?:/(?P<user_id>[^/.]+))?",
        url_name="me",
    )
    def me(self, request, user_id=None, *args, **kwargs):
        user = request.user
        if user_id is not None:
            user = get_object_or_404(User, pk=user_id)

        preference, _ = UserPreference.objects.get_or_create(user=user)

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
        serializer.save(user=user)
        return response.Response(serializer.data, status=status.HTTP_200_OK)
