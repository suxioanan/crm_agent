"""纯 Python 示例，演示动态字段、条件分支和类型化人工中断，金额为模拟数据。"""

from typing import Literal

from pydantic import BaseModel, Field


class Line(BaseModel):
    product: str = Field(title="产品名称", min_length=1)
    quantity: int = Field(title="数量", ge=1, le=10000)
    price: int = Field(title="单价（元）", gt=0, le=10000000)


class Quote(BaseModel):
    customer: str = Field(title="客户名称", min_length=1, max_length=80)
    level: Literal["普通", "重点"] = Field(title="客户等级")
    lines: list[Line] = Field(title="报价明细", min_length=1, max_length=20)


class Decision(BaseModel):
    decision: Literal["同意", "退回"] = Field(title="审核决定")
    comment: str = Field(title="审核意见", min_length=1, max_length=300)


class Advice(BaseModel):
    advice: str = Field(min_length=1, max_length=500)


class Result(BaseModel):
    total: int
    outcome: str
    advice: str | None = None
