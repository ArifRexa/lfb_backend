from rest_framework import serializers


class SwimlaneQuerySerializer(serializers.Serializer):
    start_date = serializers.DateField(required=True)
    end_date = serializers.DateField(required=True)
    group_by = serializers.ChoiceField(
        choices=["person", "client", "vertical"],
        default="person",
        required=False,
    )
    sort_by = serializers.ChoiceField(
        choices=["utilization", "name", "role"],
        default="utilization",
        required=False,
    )
    include_pipeline = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        if attrs["end_date"] < attrs["start_date"]:
            raise serializers.ValidationError(
                {"end_date": "Must be on or after start_date."}
            )
        return attrs
