"""Pydantic schemas for inventory JSON fields.

``Product.additional_info`` is a free-form JSONField. This module gives it a
typed shape so callers can validate/normalize known keys while still allowing
arbitrary extra data to pass through untouched.
"""

from __future__ import annotations

import datetime
from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProductAdditionalInfo(BaseModel):
    """Typed view over ``Product.additional_info``.

    Only ``toast_product_identifier`` is a known key; any other keys already
    present on the product are preserved via ``extra="allow"``. Unset known
    fields are dropped on dump so we never persist empty placeholders.
    """

    model_config = ConfigDict(extra="allow")

    toast_product_identifier: Optional[str] = Field(
        default=None,
        description="External Toast POS product identifier. Optional.",
    )

    def to_storage(self) -> Dict[str, Any]:
        """Serialize for saving onto the model.

        Drops unset/None known fields so ``toast_product_identifier`` is only
        written when it actually has a value, while keeping any extra keys.
        """
        return self.model_dump(exclude_none=True)


class ProductCaseInfoSchema(BaseModel):
    width: float = Field(description="Width of the case in inches")
    height: float = Field(description="Height of the case in inches")
    length: float = Field(description="Length of the case in inches")
    weight: float = Field(description="Weight of the case in pounds")
    quantity: int = Field(description="Number of units in the case")


class DynamicQtyPriceSchema(BaseModel):
    min_qty: int = Field(description="Minimum quantity for the cost")
    max_qty: int | None = Field(
        description="Maximum quantity for the cost or no limit (None)", default=None
    )
    unit_cost: float = Field(description="Cost per unit")


class ProductShopifyIntegrationSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int | str | None = Field(default="")
    last_sync_at: datetime.datetime | str | None = Field(default=None)
    inventory_item_id: int | str | None = Field(default="")

    @field_validator("last_sync_at", mode="before")
    def validate_last_sync_at(cls, v):
        if isinstance(v, datetime.datetime):
            return v.isoformat()
        return v

    @property
    def is_valid(self) -> bool:
        return self.id not in [None, ""] and self.inventory_item_id not in [None, ""]


class InventoryLocationShopifyIntegrationSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int | str | None = Field(default="")
    last_sync_at: datetime.datetime | str | None = Field(default=None)
    location_name: str | None = Field(default="")
    committed: int | None = Field(
        default=None,
        description=(
            "Shopify `committed` quantity at this location (units on unfulfilled "
            "Shopify orders). Informational only; not part of quantity_reserved."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def coerce_legacy_list(cls, value):
        if value is None or value == []:
            return {}
        if isinstance(value, list):
            first = value[0] if value else {}
            return first if isinstance(first, dict) else {}
        return value

    @field_validator("last_sync_at", mode="before")
    def validate_last_sync_at(cls, v):
        if isinstance(v, datetime.datetime):
            return v.isoformat()
        return v

    @property
    def is_valid(self) -> bool:
        return self.id not in [None, ""]
