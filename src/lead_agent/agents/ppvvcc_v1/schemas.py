"""PPVVCC 业务图 V1。每个线程处理一个商机的一轮主 GAP，图结构完全由代码维护。"""

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lead_agent.cos_nodes import instant


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Evidence(Form):
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    author: str = Field(min_length=1, max_length=60)
    quote: str = Field(min_length=1, max_length=1000)
    at: str = Field(max_length=50)

    @model_validator(mode="after")
    def timestamp(self):
        if not instant(self.at) or instant(self.at) > datetime.now(timezone.utc):
            raise ValueError("请提供带时区且不晚于当前时间的证据时间")
        return self


class Case(Form):
    project: str = Field(min_length=1, max_length=80)
    owner: str = Field(min_length=1, max_length=60)
    decision_maker: str = Field(min_length=1, max_length=60)
    evidence: list[Evidence] = Field(min_length=1, max_length=20)
    external: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def unique(self):
        if len({e.key for e in self.evidence}) != len(self.evidence):
            raise ValueError("证据编号重复")
        return self


class Score(Form):
    code: Literal["P1", "P2", "V1", "V2", "C1", "C2"]
    score: int | None = Field(ge=0, le=5, strict=True)
    reason: str = Field(min_length=1, max_length=300)
    refs: list[str] = Field(max_length=20)


class Assessment(Form):
    answer: list[Score] = Field(min_length=6, max_length=6)
