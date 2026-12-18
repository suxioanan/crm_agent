"""人工审核节点。"""
from langgraph.types import interrupt

from ..schemas import DemandDecision
from ..state import DemandState


def human_review(state: DemandState):
    """首次到达时暂停，恢复时拿到 Pydantic 答复。"""
    refs = set(state["analysis"]["evidence_ids"])
    answer = interrupt(
        {
            "title": "请逐项核实客户需求",
            "customer_name": state["customer_name"],
            "analysis": state["analysis"],
            "advice": state["advice"],
            "evidence": [
                {"id": m["id"], "content": m["content"]}
                for m in state["cleaned_messages"] if m["id"] in refs
            ],
        },
        response_schema=DemandDecision,
    )
    return {"decision": answer.decision, "comment": answer.comment}
