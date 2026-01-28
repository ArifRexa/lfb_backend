from app.utils.serializers import BaseModelSerializer
from user.models import User


class UserDetailsSerializer(BaseModelSerializer):
    """
    Serializer for User model that can be customized to include/exclude fields as needed
    """
    class Meta:
        model = User
        fields = [
            'id',
            'name',
            'username',
            'email',
            'phone',
            'address',
        ]
