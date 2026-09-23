from rest_framework import serializers


class WorkloadApplyRecommendationSerializer(serializers.Serializer):
    move_type = serializers.ChoiceField(choices=["reassign", "reschedule", "split"])
    task_id = serializers.IntegerField()
    to_user_id = serializers.IntegerField(required=False)
    shift_days = serializers.IntegerField(required=False, default=7)
    phase1_hours = serializers.FloatField(required=False)
    phase2_hours = serializers.FloatField(required=False)

    def validate(self, attrs):
        mt = attrs["move_type"]
        if mt == "reassign" and not attrs.get("to_user_id"):
            raise serializers.ValidationError(
                {"to_user_id": "Required for reassign recommendations."}
            )
        return attrs
