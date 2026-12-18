"""外部输入、模型输出、人工表单和最终结果。"""
from typing import Literal
from datetime import date

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class DTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ChatMessage(DTO):
    id: str = Field(title="消息编号", min_length=1, max_length=64)
    speaker: str = Field(title="发言人", min_length=1)
    role: Literal["customer", "sales"] = Field(
        title="发言人身份",
        json_schema_extra={"x-explicit": True, "x-enum-labels": {
            "customer": "客户", "sales": "销售"
        }},
    )
    message_type: Literal["text", "voice", "image", "video"] = Field(
        title="消息类型", json_schema_extra={"x-enum-labels": {
            "text": "文字", "voice": "语音转写",
            "image": "图片识别", "video": "视频摘要",
        }},
    )
    content: str = Field(title="原文或转写", min_length=1, max_length=2000)
    occurred_at: AwareDatetime = Field(title="发生时间")


class DemandInput(DTO):
    opportunity_id: str = Field(title="商机编号", min_length=1)
    customer_name: str = Field(title="客户名称", min_length=1)
    messages: list[ChatMessage] = Field(title="沟通记录", min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({m.id for m in self.messages}) != len(self.messages):
            raise ValueError("同一商机的消息编号不能重复")
        return self


class DemandAnalysis(DTO):
    pain: str | None
    product: str | None
    quantity: int | None = Field(gt=0, strict=True)
    budget: float | None = Field(ge=0, allow_inf_nan=False)
    delivery_date: date | None
    intention: Literal["高", "中", "低", "未知"]
    has_demand: bool
    evidence_ids: list[str]


class FollowUpAdvice(DTO):
    advice: str = Field(min_length=1, max_length=1000)


class DemandDecision(DTO):
    decision: Literal["确认", "驳回"] = Field(
        title="审核决定", json_schema_extra={"x-explicit": True}
    )
    comment: str = Field(title="审核意见", min_length=1, max_length=500)


class DemandOutput(DTO):
    opportunity_id: str
    customer_name: str
    analysis: DemandAnalysis
    advice: str | None = None
    status: Literal["CONFIRMED", "REJECTED", "NO_DEMAND", "PENDING_CONFIRM"]
    comment: str
