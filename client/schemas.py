from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, RootModel, model_validator


class CustomItemSchema(BaseModel):
    name: str = ""
    size: str | None = ""
    color: str = ""
    quantity: int = 1
    sku: str | None = ""
    unit_price: float | None = None
    unit_cost: float | None = None


class CustomItemListSchema(RootModel):
    root: list[CustomItemSchema]

    def __iter__(self):
        return iter(self.root)


class RestockSuggestionItemSchema(BaseModel):
    """Legacy shape of the JSON ``RestockSuggestion.items`` column.

    Kept only because historical migrations (client 0062/0063/0086) reference
    it via ``SchemaField``. The live PMIX pipeline in
    ``client.services.hattie_b`` builds unsaved ``client.RestockSuggestionItem``
    model instances directly and validates them with ``full_clean``.
    """

    toast_product_identifier: str = ""
    product_id: int | None = None
    product_name: str = ""
    quantity_sold: int | None = 0
    quantity_suggested: int | None = 0
    quantity_accepted: int = 0
    image: str | None = None
    minimum_order_quantity: int | None = 0
    quantity_reserved: int | None = 0

    gross_amount: float = Field(
        default=0.0, description="The gross amount of the product sales"
    )
    is_active: bool = True
    reject_reason: (
        Literal[
            "out_of_stock",
            "client_rejected",
            "overstock",
            "discontinued",
            "not_in_scout",
        ]
        | None
    ) = None

    @model_validator(mode="before")
    @classmethod
    def fill_missing_item_fields(cls, data):
        if isinstance(data, dict):
            if "quantity_accepted" not in data:
                data["quantity_accepted"] = data.get("quantity_suggested", 0) or 0
            elif data.get("quantity_accepted") is None:
                data["quantity_accepted"] = data.get("quantity_suggested", 0) or 0
            if data.get("is_active") is None:
                data["is_active"] = True
        return data

    def to_model_kwargs(self) -> dict:
        """Field values for ``client.RestockSuggestionItem`` (no FK/ordering)."""
        return {
            "product_id": self.product_id,
            "toast_product_identifier": self.toast_product_identifier or "",
            "product_name": self.product_name or "",
            "image": self.image or None,
            "quantity_sold": int(self.quantity_sold or 0),
            "quantity_suggested": int(self.quantity_suggested or 0),
            "quantity_accepted": int(self.quantity_accepted or 0),
            "minimum_order_quantity": int(self.minimum_order_quantity or 0),
            "gross_amount": Decimal(str(round(self.gross_amount or 0, 2))),
            "is_active": bool(self.is_active),
            "reject_reason": self.reject_reason or "",
        }


class RestockSuggestionItemListSchema(RootModel):
    root: list[RestockSuggestionItemSchema]

    def __iter__(self):
        return iter(self.root)

    def __len__(self):
        return len(self.root)


# Backward-compatible aliases: historical migrations (client 0062/0063) import
# these names for the legacy JSON `items` SchemaField.
RestockSuggestionItem = RestockSuggestionItemSchema
RestockSuggestionItemList = RestockSuggestionItemListSchema


class EndCustomerAddressSchema(BaseModel):
    name: str = ""
    phone: str = ""
    email: str = ""
    address_line1: str = ""
    address_line2: str = ""
    city: str = ""
    state: str = ""
    postal_code: str = ""
    country: str = ""
    latitude: float = 0.0
    longitude: float = 0.0
    is_residential: bool = True
    province_code: str = ""
    country_code: str = ""


class COAdditionalInfoSchema(BaseModel):
    shopify_order_number: str | int = Field(
        description="The order number from Shopify",
        default="",
    )


class WeightSchema(BaseModel):
    unit: str | None = None
    value: float | None = None


class DimensionsSchema(BaseModel):
    unit: str | None = None
    width: float | None = None
    height: float | None = None
    length: float | None = None


class PackageWeightSchema(BaseModel):
    weight: WeightSchema | None = None
    dimensions: DimensionsSchema | None = None


class PackageSchema(BaseModel):
    weight: WeightSchema | None = None
    dimensions: DimensionsSchema | None = None


class PackageListSchema(RootModel):
    root: list[PackageSchema]

    def __iter__(self):
        return iter(self.root)
