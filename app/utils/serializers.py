import logging
from typing import Any, Type, Union

from django.contrib.contenttypes.models import ContentType
from django.db import ProgrammingError, models
from rest_framework import serializers
from rest_framework.fields import empty
from rest_framework.serializers import Field, ModelSerializer, Serializer

from app.utils.mixins.models import CodeModelMixin, ModelMixin

RepresentorSerializerEntry = Union[
    Type[Serializer],
    tuple[Type[Serializer], dict[str, Any]],
    Serializer,
]


def representor(
    serializer_cls: Type[Serializer], **kwargs: Any
) -> RepresentorSerializerEntry:
    """Declare a nested representor serializer with optional constructor kwargs."""
    if not kwargs:
        return serializer_cls
    return (serializer_cls, kwargs)


class BaseModelSerializer(ModelSerializer):
    always_exclude_fields = (
        # "created_at",
        # "updated_at",
        "created_by",
        "updated_by",
        "deleted_at",
        # "is_active",
    )  # fields that should always be excluded

    representor_serializers: dict[
        str, RepresentorSerializerEntry
    ] = {}  # Serializer class, (class, kwargs), pre-built instance, or representor() helper.

    class Meta:
        ignore_always_exclude_fields = []  # fields that should not be always excluded

    def build_standard_field(self, field_name, model_field):
        if isinstance(model_field, models.GeneratedField):
            output_field = model_field.output_field.clone()
            output_field.name = model_field.name
            output_field.attname = model_field.attname
            output_field.model = getattr(model_field, "model", None)
            output_field.verbose_name = model_field.verbose_name
            output_field.help_text = model_field.help_text

            field_class, field_kwargs = super().build_standard_field(
                field_name, output_field
            )
            field_kwargs["read_only"] = True
            field_kwargs.pop("required", None)
            if isinstance(output_field, models.DecimalField):
                field_kwargs["normalize_output"] = True
            return field_class, field_kwargs

        field_class, field_kwargs = super().build_standard_field(
            field_name, model_field
        )
        if isinstance(model_field, models.DecimalField):
            field_kwargs["normalize_output"] = True
        return field_class, field_kwargs

    def get_field_names(self, declared_fields, info):
        fields = super().get_field_names(declared_fields, info)
        ignored = set(getattr(self.Meta, "ignore_always_exclude_fields", ()))
        excluded = set(self.always_exclude_fields) - ignored
        return [name for name in fields if name not in excluded]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if isinstance(instance, CodeModelMixin):
            data["full_code"] = instance.full_code

        model = getattr(self.Meta, "model", None)
        if model and isinstance(instance, ModelMixin):
            serializer_fields = set(self.fields)
            for field_name in model.get_choice_fields():
                if field_name in serializer_fields:
                    getter = getattr(instance, f"get_{field_name}_display")
                    data[f"{field_name}_display"] = getter()
        for field_name, entry in self.representor_serializers.items():
            if field_name not in self.fields:
                continue

            value = getattr(instance, field_name, None)
            if value is None:
                continue

            field = self.fields[field_name]
            serializer_cls, serializer_kwargs, value = self._resolve_representor_entry(
                entry, field, value
            )
            data[field_name] = serializer_cls(value, **serializer_kwargs).data

        return data

    def _resolve_representor_entry(self, entry, field, value):
        serializer_kwargs: dict[str, Any] = {"context": self.context}

        if getattr(field, "many", False):
            serializer_kwargs["many"] = True
            if hasattr(value, "all"):
                value = value.all()

        if isinstance(entry, tuple) and len(entry) == 2:
            serializer_cls, extra_kwargs = entry
            if not isinstance(extra_kwargs, dict):
                raise TypeError(
                    "representor_serializers tuple values must be (Serializer, dict)."
                )
            serializer_kwargs.update(extra_kwargs)
            if serializer_kwargs.get("many") and hasattr(value, "all"):
                value = value.all()
            return serializer_cls, serializer_kwargs, value

        if isinstance(entry, type) and issubclass(entry, Serializer):
            return entry, serializer_kwargs, value

        if isinstance(entry, Serializer):
            serializer_cls = entry.__class__
            if entry.many:
                serializer_kwargs["many"] = True
                if hasattr(value, "all"):
                    value = value.all()
            return serializer_cls, serializer_kwargs, value

        raise TypeError(
            "representor_serializers values must be a Serializer class, "
            "(Serializer, kwargs) tuple, or Serializer instance."
        )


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
        # if not choices:
        #     try:
        #         choices = {
        #             f"{ct.app_label}.{ct.model}": f"{ct.app_label}.{ct.model}"
        #             for ct in ContentType.objects.filter(
        #                 app_label__in=["library", "learning", "project"]
        #             )
        #         }
        #     except ProgrammingError:
        #         logging.error("Database is not ready yet. Skipping ContentType setup.")
        super().__init__(choices=choices, **kwargs)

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
