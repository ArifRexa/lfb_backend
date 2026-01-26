from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from user.models import Address


class AddressSerializer(BaseModelSerializer):
    class Meta:
        model = Address
        fields = '__all__'


class AddressCreateUpdateSerializer(BaseModelSerializer):
    class Meta:
        model = Address
        fields = '__all__'


class AddressListSerializer(BaseModelSerializer):
    class Meta:
        model = Address
        fields = [
            'id',
            'user',
            'name',
            'phone',
            'email',
            'address_line1',
            'address_line2',
            'city',
            'state',
            'postal_code',
            'is_residential',
            'is_billing_address',
            'is_shipping_address',
            'created_at',
            'updated_at'
        ]