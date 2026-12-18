"""前三个节点只处理数据。"""
import json
from datetime import datetime

from ..state import DemandState


def validate_input(state: DemandState):
    """限制模型输入的总字符数。类型及编号重复已在 API 入队前检查。"""
    if sum(len(m["content"]) for m in state["messages"]) > 12000:
        raise ValueError("聊天内容超过示例的 12000 字符限制，请缩小范围")
    return {}


def clean_messages(state: DemandState):
    """按真实时间排序。复制列表，保留原始输入用于审计。"""
    rows = sorted(
        state["messages"],
        key=lambda m: datetime.fromisoformat(m["occurred_at"]),
    )
    return {"cleaned_messages": rows}


def build_context(state: DemandState):
    """只给模型必要字段。客户名称、真实姓名、商机编号不用发给模型。"""
    fields = ("id", "role", "message_type", "content", "occurred_at")
    messages = [
        {key: row[key] for key in fields}
        for row in state["cleaned_messages"]
    ]
    return {"context": json.dumps({"messages": messages}, ensure_ascii=False)}
