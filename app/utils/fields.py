from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import DecimalField, JSONField
from pydantic import BaseModel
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

    def _validate(self, value: Any) -> dict | None:
        if value is None:
            return None
        if isinstance(value, self.schema):
            return value.model_dump()
        if isinstance(value, dict):
            return self.schema.model_validate(value).model_dump()
        if isinstance(value, str):
            return self.schema.model_validate_json(value).model_dump()
        return self.schema.model_validate(value).model_dump()

    def validate(self, value: Any, model_instance: Any) -> None:
        try:
            value = self._validate(value)
        except PydanticValidationError as exc:
            raise DjangoValidationError(str(exc)) from exc
        super().validate(value, model_instance)

    def from_db_value(self, value: Any, expression: Any, connection: Any) -> Any:
        return self._validate(value)

    def to_python(self, value: Any) -> Any:
        return self._validate(value)

    def get_prep_value(self, value: Any) -> Any:
        return self._validate(value)
