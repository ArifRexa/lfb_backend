from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import DecimalField, JSONField
from pydantic import BaseModel, RootModel
from pydantic import ValidationError as PydanticValidationError


class MoneyField(DecimalField):
    """Fixed-currency money field backed by Decimal."""

    def __init__(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        kwargs["decimal_places"] = kwargs.pop("decimal_places", 3)
        kwargs["max_digits"] = kwargs.pop("max_digits", 16)
        super().__init__(*args, **kwargs)


def _omit_none_keys(value: Any) -> Any:
    """Drop dict entries whose value is None so Pydantic field defaults apply."""
    if isinstance(value, list):
        return [_omit_none_keys(item) for item in value]
    if isinstance(value, dict):
        return {k: _omit_none_keys(v) for k, v in value.items() if v is not None}
    return value


class SchemaField(JSONField):
    """JSON field that validates against a Pydantic schema."""

    schema: type[BaseModel]

    def __init__(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        self.schema = kwargs.pop("schema", None)
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        if self.schema is not None:
            kwargs["schema"] = self.schema
        return name, path, args, kwargs

    def _dump(self, instance: BaseModel) -> Any:
        dumped = instance.model_dump()
        if isinstance(instance, RootModel) and isinstance(dumped, dict):
            return dumped.get("root", dumped)
        return dumped

    def _validate(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, self.schema):
            return self._dump(value)
        if isinstance(value, str):
            # Decode via JSONField so we can omit nulls before Pydantic sees them.
            value = super().to_python(value)
        return self._dump(self.schema.model_validate(_omit_none_keys(value)))

    def validate(self, value: Any, model_instance: Any) -> None:
        try:
            value = self._validate(value)
        except PydanticValidationError as exc:
            raise DjangoValidationError(str(exc)) from exc
        super().validate(value, model_instance)

    def from_db_value(self, value: Any, expression: Any, connection: Any) -> Any:
        value = super().from_db_value(value, expression, connection)
        return self._validate(value)

    def to_python(self, value: Any) -> Any:
        return self._validate(value)

    def get_prep_value(self, value: Any) -> Any:
        if self.schema is None:
            return super().get_prep_value(value)
        if isinstance(value, self.schema) or isinstance(value, dict):
            return super().get_prep_value(self._validate(value))
        if isinstance(value, list) and issubclass(self.schema, RootModel):
            return super().get_prep_value(self._validate(value))
        return super().get_prep_value(value)
