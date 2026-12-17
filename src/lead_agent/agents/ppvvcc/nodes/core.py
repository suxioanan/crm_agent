"""PPVVCC V2 事实、评分、增量复检与复检窗口。"""

from lead_agent.agents.ppvvcc import rules
from lead_agent.agents.ppvvcc.nodes import cycles, memory, verification
from lead_agent.agents.ppvvcc.nodes.review import check_targets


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
