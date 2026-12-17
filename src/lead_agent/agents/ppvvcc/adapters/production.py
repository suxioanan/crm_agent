"""正式 PPVVCC 推理契约和无业务写入的 LangGraph。只消费调用方提供的授权快照。"""

import hashlib
import json
from typing import Literal
from uuid import UUID

from langgraph.graph import END, START
from pydantic import AwareDatetime, Field, StrictBool, model_validator

from lead_agent.agents.ppvvcc import graph
from lead_agent.agents.ppvvcc.scale import SCALES
from lead_agent.agents.ppvvcc.schemas import (
    DTO,
    Code,
    Contact,
    Control,
    Fact,
    Id,
    Opportunity,
    Text,
    check_scope,
    facts,
)


class Project(Opportunity):
    """商机和版本必须来自上游，不能由调试默认值代填。"""

    id: Id
    stage_version: int = Field(ge=1)


class Primary(Contact):
    """是否已核实必须显式声明，不能依赖调试表单默认值。"""

    verified: StrictBool


class Evidence(Fact):
    """原始活动标识和版本用于结果回查。"""

    id: Id
    opportunity_id: Id
    version: int = Field(ge=1)


class Snapshot(DTO):
    opportunity: Project
    primary_contact: Primary
    evidence: list[Evidence] = Field(min_length=1, max_length=100)
    control: Control | None = None

    @model_validator(mode="after")
    def validate_links(self):
        ids = {r.id for r in self.evidence}
        if len(ids) != len(self.evidence):
            raise ValueError("重复的活动 ID")
        sources = [(e.source, e.locator) for e in self.evidence if e.locator]
        if len(set(sources)) != len(sources):
            raise ValueError("快照包含重复来源定位")
        if self.primary_contact.verified and not self.primary_contact.id:
            raise ValueError("已核实联系人必须带 ID")
        for key in [
            *ids,
            self.opportunity.id,
            self.opportunity.customer_id,
            self.primary_contact.id,
        ]:
            if key and not UUID(key).int:
                raise ValueError("无效的全零标识")
        for r in self.evidence:
            if r.opportunity_id != self.opportunity.id:
                raise ValueError("活动不属于本商机")
            check_scope(r, self.opportunity.model_dump())
            if r.author_contact_id and not UUID(r.author_contact_id).int:
                raise ValueError("发言人编号无效")
            if r.role in ("supporter", "power_supporter") and not r.author_contact_id:
                raise ValueError("支持者需提供已核实发言人编号")
        if self.control:
            refs = self.control.evidence_ids
            if len(set(refs)) != len(refs) or not set(refs) <= ids:
                raise ValueError("控制分引用无效")
        return self


class ReviewTarget(DTO):
    """上游指定任务或 GAP 的当前版本和验收标准。"""

    id: Text
    revision: int = Field(ge=1)
    target: Text
    criteria: Text
    required_contact_id: Id | None = None


class ConfirmedHistory(DTO):
    """可信 Go 服务确认过的原始推理回执及采纳维度。调用方不能填写分值。"""

    run_id: Id
    confirmation_id: str = Field(min_length=1, max_length=128)
    dimensions: list[Code] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.dimensions)) != len(self.dimensions):
            raise ValueError("重复的确认维度")
        return self


class RunRequest(DTO):
    tenant_id: str = Field(min_length=1, max_length=128)
    subject_id: str = Field(min_length=1, max_length=128)
    operation: Literal["ppvvcc", "task_review", "gap_review"]
    snapshot_id: str = Field(min_length=1, max_length=128)
    snapshot_version: int = Field(ge=1)
    as_of: AwareDatetime
    input: Snapshot
    review: ReviewTarget | None = None
    wait_for_evidence: StrictBool = False
    confirmed_history: ConfirmedHistory | None = None

    @model_validator(mode="after")
    def check_operation(self):
        from datetime import datetime, timezone

        if self.as_of > datetime.now(timezone.utc) or any(
            datetime.fromisoformat(e.occurred_at) > self.as_of
            for e in self.input.evidence
        ):
            raise ValueError("活动时间超出授权快照范围")
        if self.confirmed_history and self.operation != "ppvvcc":
            raise ValueError("只有六维分析可以引用历史分")
        if (self.operation == "ppvvcc") != (self.review is None):
            raise ValueError("仅复检需要指定目标")
        return self


class ResumeRequest(RunRequest):
    """一次补证必须重新携带完整授权快照及目标版本。"""

    resume_token: Id
    wait_for_evidence: Literal[True] = True
    task: ReviewTarget | None = None
    gap: ReviewTarget | None = None

    @model_validator(mode="after")
    def targets(self):
        if (self.operation == "ppvvcc") != bool(self.task or self.gap):
            raise ValueError("六维补证需给出任务或 GAP；独立复检继续使用 review")
        return self


def score_policy(model_name):
    """调试回放与正式结果共同记录评分版本，旧策略的确认分不自动复用。"""
    raw = json.dumps(
        ["ppvvcc-shared-v1", SCALES, model_name],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode()).hexdigest()


class ProductionAdapter:
    """只转换上游已授权的快照与提案。无调试表、审批和任务写入。"""

    standalone = True

    def __init__(self, model, baseline=None, batch=None):
        self.policy = score_policy(getattr(model, "model_name", None))
        self.baseline = baseline
        self.batch = batch

    def snapshot(self, s):
        """固定商机和活动版本。历史分仅采纳上游确认过的维度。"""
        req = RunRequest.model_validate(
            {k: s[k] for k in RunRequest.model_fields if k in s}
        )
        body = req.input.model_dump(mode="json", exclude_none=True)
        op = body["opportunity"]
        body["primary_contact"].setdefault("id", None)
        rows = facts(body["evidence"], op["id"])
        state = dict(
            **body,
            request=req.model_dump(mode="json"),
            operation=req.operation,
            review=req.review.model_dump() if req.review else {},
            context=dict(
                opportunity=op, primary_contact=body["primary_contact"], evidence=rows
            ),
            as_of=req.as_of.isoformat(),
            events=[],
            memory={"holds": [], "cycle_added": 0},
        )
        if self.batch:
            state["review_batch"] = self.batch
        if self.baseline:
            prior, delta, confirmed = self.baseline
            old = [
                d if d["key"] in confirmed else {**d, "score": None}
                for d in prior["dimensions"]
            ]
            previous = dict(analysis={"dimensions": old}, refs=prior["references"])
            c1 = next(d for d in old if d["key"] == "C1")
            if c1["score"] is not None:
                previous["control"] = {
                    k: c1[k] for k in ("score", "reason", "evidence_ids")
                }
                if not state.get("control") and not any(delta.values()):
                    state["control"] = previous["control"]
            state.update(previous=previous, history_delta=delta)
        return state

    def review_input(self, s, kind):
        return None

    def review_result(self, s, kind, report):
        return {kind: report}

    def finish(self, s):
        """将短证据编号映射回原始 UUID，仅返回建议及复核依据。"""
        req = RunRequest.model_validate(s["request"])
        return dict(
            result={**proposal(req, s, self.baseline), "score_policy": self.policy}
        )

    def nodes(self, core, checks):
        return [
            ("snapshot", self.snapshot, "接收授权快照"),
            *core,
            *checks,
            ("finish", self.finish, "输出分析提案"),
        ]

    def connect(self, g):
        g.add_edge(START, "snapshot")
        g.add_edge("snapshot", "identity")
        for key in ["dual", "task_check", "gap_check"]:
            g.add_edge(key, "finish")
        g.add_edge("finish", END)


def analyze(req: RunRequest, model, baseline=None, batch=None):
    """运行与工作台相同的核心图，恢复凭据只属于外层执行器。"""
    compiled = graph.build_graph(
        model, ProductionAdapter(model, baseline, batch)
    ).compile()
    request = req.model_dump(mode="json", exclude={"resume_token", "task", "gap"})
    # 返回实际运行的节点序列，便于逐项比对工作台轨迹，不回传节点原文。
    route = []
    for update in compiled.stream(request, stream_mode="updates"):
        route.extend(update)
        if "finish" in update:
            return {**update["finish"]["result"], "node_path": route}
    raise RuntimeError("核心图未输出提案")


def proposal(req, out, baseline):
    op = out["context"]["opportunity"]
    rows = out["context"]["evidence"]
    result = dict(
        proposal_only=True,
        opportunity_id=op["id"],
        stage_version=op["stage_version"],
        evidence_versions={r["id"]: r["version"] for r in rows},
        holds=out["audit"]["holds"],
    )
    if out.get("reports") is not None:
        result["reviews"] = out["reports"]
    if req.review:
        return {
            **result,
            **out[req.operation],
            "target_id": req.review.id,
            "target_revision": req.review.revision,
        }
    check = out["verification"]
    if baseline:
        inherited = [
            key
            for key in out["delta"]["inherited"]
            if check["verified"][key] is not None
        ]
        prior, delta, _ = baseline
        before = {d["key"]: d["score"] for d in prior["dimensions"]}
        result["history"] = {
            "changes": delta,
            "comparison": [
                dict(key=k, previous=before[k], current=check["verified"][k])
                for k in req.confirmed_history.dimensions
            ],
            **req.confirmed_history.model_dump(),
            "inherited": inherited,
            "reassessed": [
                key for key in req.confirmed_history.dimensions if key not in inherited
            ],
        }
    return {
        **result,
        **out["analysis"],
        "pending": check["pending"],
        "role_suggestions": check["roles"],
        "references": out["refs"],
        "trust": out["trust"],
        "missing_scores": out["audit"]["missing_scores"],
        "conflicts": out["audit"]["conflicts"],
        "excluded": out["audit"]["excluded"],
    }
