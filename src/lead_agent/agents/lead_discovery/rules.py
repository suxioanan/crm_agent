from __future__ import annotations

from lead_agent.agents.lead_discovery.schemas import (
    TaskStatus,
)


# 可拖入的节点采用白名单实现，只接受结构化参数。
def rule_function(spec, active):
    def rule(state):
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        if spec.kind == "quality":
            return {
                "candidates": [
                    c
                    for c in state["candidates"]
                    if c["confidence"] * 100 >= spec.value
                ]
            }
        scores = state.get("scored_candidates", [])
        if spec.kind == "filter":
            return {
                "scored_candidates": [
                    s for s in scores if s["score"]["score"] >= spec.value
                ]
            }
        if spec.kind == "limit":
            ranked = sorted(scores, key=lambda s: s["score"]["score"], reverse=True)
            return {"scored_candidates": ranked[: spec.value]}
        if spec.metric == "best_score":
            value = max((s["score"]["score"] for s in scores), default=0)
        else:
            value = len(
                state.get(
                    "scored_candidates",
                    state.get("matched_candidates", state["candidates"]),
                )
            )
        return {
            "branch_decision": {
                "node": spec.id,
                "value": value,
                "threshold": spec.value,
                "port": "yes" if value >= spec.value else "no",
            }
        }

    rule.__name__ = spec.id
    rule.workflow_spec = spec
    return rule
