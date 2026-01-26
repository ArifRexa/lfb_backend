from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from user.models import Address


class AddressSerializer(BaseModelSerializer):
    
    class Meta:
        model = Address
        fields = "__all__"
