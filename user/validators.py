from django.core.exceptions import ValidationError
from pydantic import BaseModel, Field, ValidationError as PydanticValidationError


class AdditionalRolesValidator(BaseModel):
    warehouse_process_po_delivery: bool = Field(
        default=False, description="Whether the user can process the delivery of a PO"
    )
    production_process_shipment: bool = Field(
        default=False,
        description="Whether the user can process the shipment of a production order",
    )


def validate_additional_roles(value):
    try:
        return AdditionalRolesValidator.model_validate(value or {}).model_dump()
    except PydanticValidationError as exc:
        raise ValidationError(exc.errors()) from exc
