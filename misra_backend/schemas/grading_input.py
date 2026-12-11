from decimal import Decimal
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field


class GradeRequest(BaseModel):
    mode: Literal["text_only", "image_text", "auto"] = "text_only"


class ContinueGradeRequest(BaseModel):
    from_job_id: str = Field(min_length=1, max_length=36)


class ManualMarkRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    token: str = Field(pattern=r'^[a-f0-9]{64}$')
    marks: dict[str, Annotated[Decimal, Field(ge=0, le=9999.99, decimal_places=2)]] = Field(min_length=1, max_length=150)
    notes: str = Field(default='', max_length=2000)
