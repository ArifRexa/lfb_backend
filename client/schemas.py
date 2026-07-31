from pydantic import BaseModel, RootModel


class CustomItemSchema(BaseModel):
    name: str
    size: str = ""
    color: str = ""
    quantity: int = 1
    sku: str = ""
    unit_price: float | None = None
    unit_cost: float | None = None


class CustomItemListSchema(RootModel):
    root: list[CustomItemSchema]
