"""Typed schemas for JSON fields stored on users."""

from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field


class UserAdditionalInfo(BaseModel):
    """Typed view over ``User.additional_info``.

    Only ``toast_store_identifier`` is a known key; any other keys already
    present on the user are preserved via ``extra="allow"``. Unset known
    fields are dropped on dump so we never persist empty placeholders.
    """

    model_config = ConfigDict(extra="allow")

    toast_store_identifier: Optional[str] = Field(
        default=None,
        description="External Toast POS store identifier. Optional.",
    )

    def to_storage(self) -> Dict[str, Any]:
        """Drop unset/None known fields while preserving arbitrary extra keys."""
        return self.model_dump(exclude_none=True)
