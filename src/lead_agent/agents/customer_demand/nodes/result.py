"""只有人工确认才能形成 CONFIRMED。"""
from ..state import DemandState


def ignore(state: DemandState):
    return {"status": "NO_DEMAND", "comment": "未识别到明确采购需求"}


def reject(state: DemandState):
    return {"status": "REJECTED"}


def finish(state: DemandState):
    """保留审核意见。缺少明确结果时拒绝默认通过。"""
    if state.get("decision") == "确认":
        return {"status": "CONFIRMED"}
    if state.get("status") not in {"NO_DEMAND", "REJECTED", "PENDING_CONFIRM"}:
        raise ValueError("缺少有效结束状态")
    return {"status": state["status"]}
