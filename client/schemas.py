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


class RestockSuggestionItem(BaseModel):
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
    reject_reason: Literal["out_of_stock", "client_rejected", "overstock"] | None = None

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


class RestockSuggestionItemList(RootModel):
    root: list[RestockSuggestionItem]

    def __iter__(self):
        return iter(self.root)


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
