from django.contrib.contenttypes.models import ContentType
from rest_framework import serializers
from rest_framework.serializers import ModelSerializer, Field
from rest_framework.fields import empty

from app.utils.mixins.models import CodeModelMixin, ModelMixin


class BaseModelSerializer(ModelSerializer):
    always_exclude_fields = (
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "deleted_at",
        "is_active",
    )  # fields that should always be excluded

    class Meta:
        ignore_always_exclude_fields = []  # fields that should not be always excluded

    def get_field_names(self, declared_fields, info):
        fields = super().get_field_names(declared_fields, info)
        excluded_fields = (
            set(self.always_exclude_fields)
            - set(self.Meta.ignore_always_exclude_fields)
            if getattr(self.Meta, "ignore_always_exclude_fields", None)
            else self.always_exclude_fields
        )
        return [f for f in fields if f not in excluded_fields]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if isinstance(instance, CodeModelMixin):
            data["full_code"] = instance.full_code
        if isinstance(instance, ModelMixin):
            for i in self.Meta.model.get_choice_fields():
                data[f"{i}_display"] = getattr(instance, f"get_{i}_display")()
        return data


class ExtendableModelSerializer(BaseModelSerializer):
    extend_field_serializers = {}

    def __init__(self, instance=None, data=empty, **kwargs):
        super().__init__(instance, data=data, **kwargs)
        for i in self.context.get("extendable_fields", []):
            field: Field = self.extend_field_serializers[i]
            if field.source == i:
                field.source = None  # so that we dont get redundant name error
            self.fields.update(**{i: field})


class URLSerializer(serializers.Serializer):
    url = serializers.URLField()


class ContentTypeByNameSerializer(serializers.ChoiceField):
    def __init__(self, choices=[], **kwargs):
        # Don't query database at import time - defer to runtime
        super().__init__(choices=choices or [], **kwargs)

    @property
    def choices(self):
        # Lazily load choices at runtime when needed
        if not self._choices:
            try:
                self._choices = {
                    f"{ct.app_label}.{ct.model}": f"{ct.app_label}.{ct.model}"
                    for ct in ContentType.objects.filter(
                        app_label__in=["library", "learning", "project"]
                    )
                }
            except Exception:
                # If database not ready (e.g., during migrations), return empty dict
                self._choices = {}
        return self._choices

    @choices.setter
    def choices(self, value):
        self._choices = value

    def to_representation(self, value):
        if not value:
            return None
        return f"{value.app_label}.{value.model}"

    def to_internal_value(self, data):
        if not isinstance(data, str) or "." not in data:
            raise serializers.ValidationError(
                "Invalid format. Expected 'app_label.model', e.g. 'auth.user'."
            )

        app_label, model = data.split(".", 1)
        try:
            return ContentType.objects.get(
                app_label=app_label.lower(), model=model.lower()
            )
        except ContentType.DoesNotExist:
            raise serializers.ValidationError(f"Invalid content type: {data}")
