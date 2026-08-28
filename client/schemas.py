from pydantic import BaseModel, Field, RootModel


class CustomItemSchema(BaseModel):
    name: str
    size: str | None = ""
    color: str = ""
    quantity: int = 1
    sku: str = ""
    unit_price: float | None = None
    unit_cost: float | None = None


class CustomItemListSchema(RootModel):
    root: list[CustomItemSchema]


class RestockSuggestionItem(BaseModel):
    toast_product_identifier: str = ""
    product_id: int | None = None
    product_name: str = ""
    quantity_sold: int = 0
    quantity_suggested: int = 0
    quantity_accepted: (
        int  # initially accepted quantity is the same as the quantity suggested
    )
    image: str | None = None
    minimum_order_quantity: int | None = 0
    quantity_reserved: int | None = 0

    gross_amount: float = Field(
        default=0.0, description="The gross amount of the product sales"
    )
    is_active: bool = True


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
