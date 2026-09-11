from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)


class ShopifyGqlModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class ShopifyQuantity(ShopifyGqlModel):
    name: str
    quantity: int = 0


class ShopifyLocationRef(ShopifyGqlModel):
    id: str
    name: str


class ShopifyInventoryLevel(ShopifyGqlModel):
    location: ShopifyLocationRef
    quantities: list[ShopifyQuantity] = Field(default_factory=list)

    def _qty(self, name: str) -> int:
        return next((q.quantity for q in self.quantities if q.name == name), 0)

    @computed_field
    @property
    def available(self) -> int:
        return self._qty("available")

    @computed_field
    @property
    def on_hand(self) -> int:
        return self._qty("on_hand")

    @computed_field
    @property
    def committed(self) -> int:
        return self._qty("committed")


class ShopifyProductRef(ShopifyGqlModel):
    id: str
    title: str
    total_inventory: int = Field(alias="totalInventory", default=0)


class ShopifyVariantRef(ShopifyGqlModel):
    id: str
    title: str
    sku: str | None = None
    inventory_quantity: int = Field(alias="inventoryQuantity", default=0)
    product: ShopifyProductRef | None = None


class ShopifyInventoryItem(ShopifyGqlModel):
    id: str
    sku: str | None = None
    tracked: bool = False
    variant: ShopifyVariantRef | None = None
    inventory_levels: list[ShopifyInventoryLevel] = Field(
        default_factory=list, alias="inventoryLevels"
    )

    @field_validator("inventory_levels", mode="before")
    @classmethod
    def unwrap_edges(cls, value):
        if isinstance(value, dict) and "edges" in value:
            return [(edge.get("node") or {}) for edge in (value.get("edges") or [])]
        return value or []


class ShopifyInventoryBySkuData(ShopifyGqlModel):
    items: list[ShopifyInventoryItem] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def unwrap_inventory_items(cls, value):
        if isinstance(value, list):
            return {"items": value}
        if not isinstance(value, dict):
            return value
        if "items" in value:
            return value
        payload = value.get("inventoryItems") or value.get("inventory_items")
        if isinstance(payload, dict):
            return {"items": payload.get("nodes") or []}
        if isinstance(payload, list):
            return {"items": payload}
        return value
