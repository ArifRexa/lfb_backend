"""Pydantic schemas for inventory JSON fields.

``Product.additional_info`` is a free-form JSONField. This module gives it a
typed shape so callers can validate/normalize known keys while still allowing
arbitrary extra data to pass through untouched.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field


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
