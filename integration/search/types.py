"""
Pydantic schema for email documents in Meilisearch.
"""
import datetime
from pydantic import BaseModel, field_validator


class EmailDocument(BaseModel):
    id: int
    message_id: str = ""
    thread_id: str = ""
    subject: str = ""
    body_text: str = ""
    sender_email: str = ""
    sender_name: str = ""
    client_id: int | None = None
    client_name: str = ""
    project_id: int | None = None
    project_name: str = ""
    received_at: str | None = None
    has_attachments: bool = False
    attachments_count: int = 0
    attachment_names: str = ""  # Space-separated filenames for search
    attachment_types: list[str] = []  # MIME types
    attachment_asset_ids: list[int] = []  # Asset IDs for linking
    is_processed_by_ai: bool = False

    @field_validator("received_at", mode="before")
    def validate_datetime(cls, v):
        if v is not None and isinstance(v, datetime.datetime):
            return v.isoformat()
        return v
