"""正式执行的快照差异、已确认评分引用和跨请求 LangGraph 等待点。"""

import hashlib
import json
from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from lead_agent.agents.ppvvcc.adapters.production import ResumeRequest, analyze


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def manifest(req):
    """仅持久化授权范围和证据的摘要，不在检查点复制客户原文。"""
    snap = req.input
    return dict(
        scope=fingerprint(
            [snap.opportunity.model_dump(), snap.primary_contact.model_dump()]
        ),
        project=snap.opportunity.id,
        cutoff=req.as_of.isoformat(),
        items={
            e.id: [e.version, fingerprint(e.model_dump(mode="json", exclude_none=True))]
            for e in snap.evidence
        },
        targets=fingerprint(
            [
                t.model_dump() if t else None
                for t in (
                    req.review,
                    getattr(req, "task", None),
                    getattr(req, "gap", None),
                )
            ]
        ),
    )


def changes(old, new):
    left, right = old["items"], new["items"]
    for k in left.keys() & right.keys():
        if right[k][0] < left[k][0] or (
            right[k][0] == left[k][0] and right[k] != left[k]
        ):
            raise HTTPException(409, "证据版本回退或同版本内容变化，请重新核对")
    return dict(
        added=sorted(right.keys() - left.keys()),
        removed=sorted(left.keys() - right.keys()),
        changed=sorted(k for k in left.keys() & right.keys() if left[k] != right[k]),
        scope_changed=old["scope"] != new["scope"],
    )


def validate_source(req, prior, result, resuming=False):
    """限制同租户、主体和商机。阶段、联系人或验收条件变化需另起分析。"""
    old = prior.get("_manifest")
    if (
        not old
        or prior["tenant_id"] != req.tenant_id
        or prior["subject_id"] != req.subject_id
        or prior["operation"] != req.operation
        or old["project"] != req.input.opportunity.id
    ):
        raise HTTPException(409, "历史来源或执行范围不匹配")
    if req.snapshot_version <= prior[
        "snapshot_version"
    ] or req.as_of < datetime.fromisoformat(old["cutoff"]):
        raise HTTPException(409, "需要更高版本的授权快照，截止时间不可回退")
    new = manifest(req)
    delta = changes(old, new)
    if resuming:
        if not result or result.get("resume_token") != req.resume_token:
            raise HTTPException(409, "暂停凭据不匹配")
        if delta["scope_changed"] or (
            (prior.get("parent_run_id") or req.review)
            and old["targets"] != new["targets"]
        ):
            raise HTTPException(409, "商机、联系人或目标已变更，请新建分析")
        if not any(delta[k] for k in ("added", "changed", "removed")):
            raise HTTPException(409, "没有新增、更正或移出的证据")
    else:
        if not result or result.get("holds"):
            raise HTTPException(409, "历史分析不可用")
        eligible = {
            d["key"]
            for d in result.get("dimensions", [])
            if d["score"] is not None and d["evidence_ids"]
        }
        if not set(req.confirmed_history.dimensions) <= eligible:
            raise HTTPException(409, "已确认维度没有可引用的历史评分")
    return delta


def execute_thread(req, model, receipt, saver, baseline):
    """外层图保存消费进度。恢复时只重放无副作用的等待节点，分析子图使用新快照。"""
    output = {}
    graph = StateGraph(dict)
    config = {"configurable": {"thread_id": receipt["thread_id"]}}
    resuming = isinstance(req, ResumeRequest)

    def compute(state):
        current = manifest(req)
        delta = changes(state["manifest"], current) if state else None
        batch = None
        supporting = set()
        if delta:
            supporting = (
                set(state["supporting"]) | set(delta["added"] + delta["changed"])
            ) & current["items"].keys()
            if req.operation == "ppvvcc":
                batch = dict(
                    ids=sorted(supporting),
                    targets={
                        k: t.model_dump()
                        for k, t in (("task_review", req.task), ("gap_review", req.gap))
                        if t
                    },
                    reason=None
                    if delta["added"] or delta["changed"]
                    else "原证据已移出，缺少新的可用证据",
                )
        output.update(analyze(req, model, baseline, batch))
        if delta:
            output["delta"] = delta
        if req.operation == "ppvvcc":
            reports = output.get("reviews", {})
            output["reviews"] = reports
            ready = bool(reports) and all(
                r["outcome"] == "ready_for_confirmation" for r in reports.values()
            )
        else:
            ready = output["outcome"] == "ready_for_confirmation"
        return dict(
            manifest=current,
            supporting=sorted(supporting),
            ready=ready,
            run_id=receipt["run_id"],
            token=str(uuid4()),
        )

    def wait(state):
        resumed = interrupt({"run_id": state["run_id"], "token": state["token"]})
        if resumed != state["token"]:
            raise ValueError("恢复凭据失效")
        return state

    graph.add_node("analyze_snapshot", compute)
    graph.add_node("wait_evidence", wait)
    graph.add_edge(START, "analyze_snapshot")
    graph.add_conditional_edges(
        "analyze_snapshot", lambda s: END if s["ready"] else "wait_evidence"
    )
    graph.add_edge("wait_evidence", "analyze_snapshot")
    app = graph.compile(checkpointer=saver)
    if resuming:
        config["configurable"]["checkpoint_id"] = receipt["_checkpoint"]
        before = app.get_state(config)
        if (
            before.next != ("wait_evidence",)
            or before.values["run_id"] != receipt["parent_run_id"]
            or before.values["token"] != req.resume_token
        ):
            raise ValueError("暂停点与请求不匹配")
        argument = Command(resume=req.resume_token)
    else:
        argument = {}
    # 使用本次调用自己的 checkpoint，避免超时重试分支相互覆盖。
    final_config = None
    for event in app.stream(argument, config=config, stream_mode="checkpoints"):
        final_config = event["config"]
    if not output or not final_config:
        raise RuntimeError("执行未生成结果")
    snap = app.get_state(final_config)
    if snap.values["run_id"] != receipt["run_id"]:
        raise RuntimeError("执行版本冲突")
    if snap.next:
        if snap.next != ("wait_evidence",) or not snap.interrupts:
            raise RuntimeError("执行中断异常")
        output["resume_token"] = snap.values["token"]
        receipt["_checkpoint"] = snap.config["configurable"]["checkpoint_id"]
    else:
        receipt.pop("_checkpoint", None)
    return output
