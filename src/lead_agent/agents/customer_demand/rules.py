"""本例校验引用来源和基本结构，最终语义由销售核对。"""
from .state import DemandState


def validate_analysis(state: DemandState):
    """即使模型说有需求，也必须核对每个引用。"""
    allowed = {
        m["id"] for m in state["cleaned_messages"]
        if m["role"] == "customer" and m["message_type"] in ("text", "voice")
    }
    analysis = state["analysis"]
    refs = analysis["evidence_ids"]
    if len(refs) != len(set(refs)) or not set(refs) <= allowed:
        raise ValueError("引用重复、编号不存在或来源不允许")
    if analysis["has_demand"] and not refs:
        raise ValueError("有采购意向却未提供证据")
    return {"valid": True}


def check_demand(state: DemandState):
    """输出路由值，具体跳到哪里由 graph.py 决定。"""
    if not state["valid"]:
        raise ValueError("分析尚未通过校验")
    return {"route": "advice" if state["analysis"]["has_demand"] else "ignore"}
