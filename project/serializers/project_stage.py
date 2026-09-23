from django.db import transaction
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from project.models import ProjectStage, ProjectStageTemplate


class ProjectStageListSerializer(serializers.ListSerializer):
    @transaction.atomic
    def create(self, validated_data):
        stages = [ProjectStage(**item) for item in validated_data]
        return ProjectStage.objects.bulk_create(stages)


class ProjectStageSerializer(BaseModelSerializer):
    class Meta:
        model = ProjectStage
        list_serializer_class = ProjectStageListSerializer
        fields = [
            "id",
            "name",
            "project",
            "is_shown",
            "ordering",
            "remind_days",
            "estimated_at",
            "reached_at",
            "created_at",
            "updated_at",
            "is_active",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class ProjectStageNestedWriteSerializer(BaseModelSerializer):
    """Stage payload nested under a template create/update (project stays null)."""

    class Meta:
        model = ProjectStage
        fields = [
            "name",
            "is_shown",
            "ordering",
            "remind_days",
            "estimated_at",
            "reached_at",
        ]


class ProjectStageTemplateSerializer(BaseModelSerializer):
    stages = ProjectStageNestedWriteSerializer(many=True, required=False)

    class Meta:
        model = ProjectStageTemplate
        fields = [
            "id",
            "name",
            "description",
            "work_type",
            "stages",
            "created_at",
            "updated_at",
            "is_active",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        stages = instance.stages.order_by("ordering", "id")
        data["stages"] = ProjectStageSerializer(
            stages, many=True, context=self.context
        ).data
        return data

    @transaction.atomic
    def create(self, validated_data):
        stages_data = validated_data.pop("stages", [])
        template = ProjectStageTemplate.objects.create(**validated_data)
        if stages_data:
            stages = [ProjectStage(**stage) for stage in stages_data]
            project_stages = ProjectStage.objects.bulk_create(stages)
            template.stages.set(project_stages)
        return template

    @transaction.atomic
    def update(self, instance, validated_data):
        stages_data = validated_data.pop("stages", serializers.empty)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if stages_data is not serializers.empty:
            stages = [ProjectStage.objects.create(**stage) for stage in stages_data]
            instance.stages.set(stages)
        return instance
