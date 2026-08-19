from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from user.models import Address
from user.serializers import UserBasicInfoSerializer


class AddressSerializer(BaseModelSerializer):
    representor_serializers = {"user": UserBasicInfoSerializer}

    class Meta:
        model = Address
        fields = "__all__"
