"""PPVVCC V2 共享的 LangGraph 节点、状态结构和执行顺序。"""

from typing import TypedDict

from langgraph.graph import StateGraph

from lead_agent import role_profiles
from lead_agent import workroom_cycles as cycles
from lead_agent import workroom_memory as memory
from lead_agent import workroom_rules as rules
from lead_agent import workroom_verification as verification
from lead_agent.workroom_review import check_targets


class State(TypedDict, total=False):
    contact_candidates: list
    contact_review: dict
    opportunity: dict
    primary_contact: dict
    evidence: list
    history: list
    bindings: list
    load_archive: bool
    previous: dict
    baseline: str
    signature: str
    source_rows: list
    cycle_model: str
    cycle_code: str
    archive_gaps: list
    delta: dict
    evidence_mode: str
    archive: dict
    profiles: list
    memory: dict
    trust: dict
    proposals: list
    verification: dict
    role_decisions: list
    as_of: str | None
    audit: dict
    events: list
    verified: list
    issues: list
    scored: list
    control: dict
    context: dict
    versions: dict
    analysis_id: str
    raw: dict
    refs: dict
    analysis: dict
    total: int | None
    confirmed: bool
    gaps: list
    primary: str
    plan: dict
    task: dict
    feedback: dict
    task_review: dict
    gap_review: dict
    route: str
    completed: list
    result: dict
    # 只在单次授权快照入口使用。与本地业务表单隔离。
    tenant_id: str
    subject_id: str
    snapshot_id: str
    snapshot_version: int
    input: dict
    wait_for_evidence: bool
    confirmed_history: dict
    request: dict
    operation: str
    review: dict
    history_delta: dict
    review_batch: dict
    reports: dict


class Core:
    """所有运行方式共享的事实、评分、计划和复检节点。只接受适配器提供的材料。"""

    def __init__(self, model, adapter):
        self.adapter = adapter
        self.model = model

    def extract_events(self, s):
        """按证据批次提取事实，复用当前快照的有效缓存。"""
        return cycles.extract(self.model, s)

    def assess(self, s):
        """已核验的阻碍生成 GAP 与行动建议。"""
        return cycles.plan(self.model, s)

    def revalidate(self, s):
        """使用补证窗口与执行目标复检。正式结果不携带模拟业务状态。"""
        pending = s.get("review_batch")
        if not pending:
            return cycles.revalidate(self.model, s)
        rows = [r for r in s["context"]["evidence"] if r["id"] in pending["ids"]]
        trusted = {t["evidence_id"] for t in s["trust"].values() if t["level"] == "A"}
        reason = pending.get("reason")
        if s["audit"]["holds"] or s["audit"]["conflicts"]:
            reason = "身份、归属或证据冲突尚未解决"
        targets = pending["targets"]
        reports = check_targets(
            self.model,
            s["context"]["opportunity"],
            rows,
            targets,
            trusted,
            reason=reason,
        )
        return dict(
            reports={
                k: {
                    **v,
                    "target_id": targets[k]["id"],
                    "target_revision": targets[k]["revision"],
                }
                for k, v in reports.items()
            }
        )

    def task_check(self, s):
        """只检查本版任务目标，输出建议，不验收或下发任务。"""
        return self.check(s, "task_review")

    def gap_check(self, s):
        """对照独立的 GAP 消除标准，不以任务完成代替 GAP 关闭。"""
        return self.check(s, "gap_review")

    def check(self, s, kind):
        query = self.adapter.review_input(s, kind)
        if query and query.get("reuse"):
            return {kind: query["reuse"]}
        window = query or s
        rows = query["rows"] if query else s["context"]["evidence"]
        subject = query["target"] if query else s["review"]
        trusted = {
            t["evidence_id"] for t in window["trust"].values() if t["level"] == "A"
        }
        audit = window["audit"]
        warning = (
            "联系人、归属或活动内容存在冲突，请复核后重新提交"
            if audit["holds"] or audit["conflicts"]
            else None
        )
        report = check_targets(
            self.model,
            s["context"]["opportunity"],
            rows,
            {kind: subject},
            trusted,
            warning=warning,
        )[kind]
        return self.adapter.review_result(s, kind, report)


def review_window(s, rows):
    """为工作台手工提交的成果重建独立复检所需的证据窗口。"""
    window = dict(
        context={**s["context"], "evidence": rows},
        evidence=rows,
        events=[],
        memory={"holds": []},
        bindings=s.get("bindings", []),
        archive=s.get("archive", {}),
    )
    for step in (memory.resolve, rules.coverage, rules.timeline, verification.trust):
        window.update(step(window))
    return window


def compare(s):
    """上游可只提供已确认的版本差异。没有外部基线时使用原始快照计算。"""
    if "history_delta" in s:
        return dict(
            delta=dict(
                revision=0,
                job=None,
                enabled=True,
                unchanged=False,
                carried=0,
                inherited=[],
                reviews=[],
                retained=[],
                closed=[],
                new_gaps=[],
                **s["history_delta"],
            )
        )
    return cycles.compare(s)


def build_graph(model, adapter):
    """唯一定义核心图。适配器只装配输入、输出和本地人工交互边。"""
    core = Core(model, adapter)
    graph = StateGraph(State)
    nodes = [
        ("identity", memory.resolve, "映射商机联系人"),
        ("profile_reuse", role_profiles.reuse, "复用角色档案"),
        ("coverage", rules.coverage, "覆盖与角色核查"),
        ("compare", compare, "识别新增与更正"),
        ("extract_events", core.extract_events, "提取原文事实"),
        ("timeline", rules.timeline, "时间线与冲突"),
        ("trust", verification.trust, "证据可信度分级"),
        ("infer_roles", verification.infer_roles, "业务角色推断"),
        ("score", rules.score, "按量表定档"),
        ("inherit", cycles.inherit, "复核上轮评分"),
        ("assess", core.assess, "阻碍与行动建议"),
        ("validate", rules.review_draft, "核验分数与引用"),
        ("reconcile", cycles.reconcile, "关联历史差距"),
        ("revalidate", core.revalidate, "增量复检计划与差距"),
        ("dual", verification.dual, "已核实与待核实分"),
    ]
    checks = [
        ("task_check", core.task_check, "任务复检"),
        ("gap_check", core.gap_check, "GAP 复检"),
    ]
    for order, (key, fn, title) in enumerate(adapter.nodes(nodes, checks)):
        graph.add_node(key, fn, metadata={"title": title, "order": order})
    for left, right in zip(nodes, nodes[1:]):
        if left[0] == "compare" and adapter.standalone:
            graph.add_conditional_edges(
                "compare",
                lambda s: (
                    "extract_events" if s["operation"] == "ppvvcc" else "timeline"
                ),
                ["extract_events", "timeline"],
            )
        elif left[0] == "trust" and adapter.standalone:
            routes = {
                "ppvvcc": "infer_roles",
                "task_review": "task_check",
                "gap_review": "gap_check",
            }
            graph.add_conditional_edges("trust", lambda s: s["operation"], routes)
        else:
            graph.add_edge(left[0], right[0])
    adapter.connect(graph)
    return graph
