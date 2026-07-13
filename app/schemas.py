from pydantic import BaseModel, Field


class PackageSchema(BaseModel):
    """
    USA Standard Units
    weight: pounds
    length: inches
    width: inches
    height: inches
    """

    weight: float = Field(default=0.0)
    length: float = Field(default=0.0)
    width: float = Field(default=0.0)
    height: float = Field(default=0.0)
