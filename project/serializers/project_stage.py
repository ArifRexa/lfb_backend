from django.db import transaction
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from project.models import ProjectStage, ProjectStageTemplate


class ProjectStageListSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = ProjectStage
        fields = "__all__"
        read_only_fields = ["created_at", "updated_at"]
        validators = []

    @classmethod
    @transaction.atomic
    def upsert(cls, project_id, items_data) -> list[ProjectStage]:
        existing = ProjectStage.objects.filter(project_id=project_id).in_bulk()
        to_update = []
        to_create = []
        fields = set()
        result = []

        for data in items_data:
            name = (data.get("name") or "").strip()
            pk = data.get("id")
            if existing_item := existing.pop(pk, None):
                for key, value in data.items():
                    if key in ("id", "project"):
                        continue
                    setattr(existing_item, key, value)
                    fields.add(key)
                to_update.append(existing_item)
                result.append(("update", existing_item))
            elif name:
                payload = {
                    key: value
                    for key, value in data.items()
                    if key not in ("id", "project")
                }
                stage = ProjectStage(**payload, project_id=project_id)
                to_create.append(stage)
                result.append(("create", stage))

        if existing:
            ProjectStage.objects.filter(pk__in=existing.keys()).delete()

        created = (
            ProjectStage.objects.bulk_create(to_create) if to_create else []
        )
        if to_update and fields:
            ProjectStage.objects.bulk_update(to_update, list(fields))

        created_iter = iter(created)
        return [
            next(created_iter) if kind == "create" else obj for kind, obj in result
        ]


class ProjectStageSerializer(BaseModelSerializer):
    class Meta:
        model = ProjectStage
        fields = "__all__"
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
