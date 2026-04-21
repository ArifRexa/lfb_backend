import logging
from typing import Type
from django.contrib.contenttypes.models import ContentType
from django.db import ProgrammingError
from django.db import models
from rest_framework import serializers
from rest_framework.serializers import ModelSerializer, Field, Serializer
from rest_framework.fields import empty

from app.utils.mixins.models import CodeModelMixin, ModelMixin


class BaseModelSerializer(ModelSerializer):
    always_exclude_fields = (
        # "created_at",
        # "updated_at",
        "created_by",
        "updated_by",
        "deleted_at",
        "is_active",
    )  # fields that should always be excluded

    representor_serializers: dict[
        str, Type[Serializer]
    ] = {}  # if provided, these serializers will be used to represent the related objects. i.e. if a field is a foreign key, it will be represented by the serializer provided in this dictionary.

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
            return field_class, field_kwargs

        return super().build_standard_field(field_name, model_field)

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

        for field_name, serializer_cls in self.representor_serializers.items():
            if field_name not in self.fields:
                continue

            value = getattr(instance, field_name, None)
            if value is None:
                continue

            serializer_kwargs = {}
            field = self.fields[field_name]
            if getattr(field, "many", False):
                serializer_kwargs["many"] = True
                # When the value is a RelatedManager we need the queryset behind it.
                if hasattr(value, "all"):
                    value = value.all()

            data[field_name] = serializer_cls(value, **serializer_kwargs).data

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
