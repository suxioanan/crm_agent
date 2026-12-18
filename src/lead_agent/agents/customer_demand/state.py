"""LangGraph 在单次运行内共享的状态。所有值都能序列化为 JSON。"""
from typing import TypedDict


class DemandState(TypedDict, total=False):
    opportunity_id: str
    customer_name: str
    messages: list[dict]
    cleaned_messages: list[dict]
    context: str
    analysis: dict
    valid: bool
    route: str
    advice: str
    decision: str
    comment: str
    status: str
