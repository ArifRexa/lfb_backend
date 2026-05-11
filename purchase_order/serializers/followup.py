from app.utils.serializers import BaseModelSerializer
from purchase_order.models import VendorFollowup, VendorFollowUpAction


class VendorFollowupSerializer(BaseModelSerializer):
    class Meta:
        model = VendorFollowup
        fields = "__all__"


class VendorFollowUpActionSerializer(BaseModelSerializer):
    class Meta:
        model = VendorFollowUpAction
        fields = "__all__"


class VendorFollowUpActionListSerializer(BaseModelSerializer):
    order_code = None

    class Meta:
        model = VendorFollowUpAction
        fields = [
            "id",
            "order",
            "action_type",
            "state",
            "parameters",
            "created_at",
            "sent_at",
            "error_message",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["order"] = None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["order_code"] = instance.order.po_number if instance.order else None
        data["vendor_name"] = instance.order.vendor.name if instance.order and instance.order.vendor else None
        data["days_since_sent"] = instance.order.days_since_sent if instance.order else 0
        return data