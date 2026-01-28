from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from user.models import Address
from user.serializers.user import UserDetailsSerializer


class AddressSerializer(BaseModelSerializer):
    user = UserDetailsSerializer(read_only=True)
    class Meta:
        model = Address
        fields = "__all__"
