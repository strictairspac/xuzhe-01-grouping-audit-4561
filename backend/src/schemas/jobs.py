from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.inputs import BatchTerms, Payload


class BatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=100)
    data: Payload
    # 承运方与整批抵扣上限；登记预付款也在受理时一次完成。
    terms: BatchTerms = Field(default_factory=BatchTerms)


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_id: UUID
