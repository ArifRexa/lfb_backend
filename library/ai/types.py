import datetime
from pydantic import BaseModel, field_validator

from library.constants import FileTypeChoices


class FileData(BaseModel):
    id: int
    name: str
    description: str = ""
    file_type: FileTypeChoices | str = ""
    project_id: int | None = None
    project_name: str = ""
    client_id: int | None = None
    client_name: str = ""
    created_by_id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    file: str = ""
    file_size: str = ""
    tags: list = []
    asset_type: str = ""
    content_type_name: str = ""
    content_type_id: int | None = None

    @field_validator("created_at", "updated_at", mode="before")
    def validate_datetime(cls, v: datetime.datetime):
        if v is not None:
            return v.isoformat()
