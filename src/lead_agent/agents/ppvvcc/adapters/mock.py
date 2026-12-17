"""调试工作台节点清单、边和复检结果适配。"""

from langgraph.graph import END, START

from lead_agent.agents.ppvvcc import graph
from lead_agent.agents.ppvvcc.nodes import cycles, memory
from lead_agent.agents.ppvvcc.nodes.contacts import (
    confirm,
    recheck,
    resolve_primary,
    role_review,
    verify_primary,
)
from lead_agent.agents.ppvvcc.nodes.evidence import (
    collect,
    finish,
    gap_close,
    task_confirm,
)
from lead_agent.agents.ppvvcc.nodes.planning import (
    current,
    dispatch,
    edit_plan,
    feedback,
    select_gap,
)
from lead_agent.agents.ppvvcc.schemas import (
    snapshot,
)


class MockAdapter:
    """本地业务模拟。工作台负责人工干预与模拟台账，分析规则由共享图执行。"""

    standalone = False

    def review_input(self, s, kind):
        if (
            kind == "gap_review"
            and s["feedback"].get("dynamic")
            and s.get("gap_review")
        ):
            return dict(reuse=s["gap_review"])
        rows = s["feedback"]["evidence"]
        # 补证是新的证据窗口，复检时重新核对绑定、冲突和可信度。
        review = graph.review_window(s, rows)
        target = s["task"]["snapshot"] if kind == "task_review" else current(s)
        return dict(
            rows=review["context"]["evidence"],
            target=target,
            audit=review["audit"],
            trust=review["trust"],
        )

    def review_result(self, s, kind, report):
        if kind == "task_review":
            return dict(
                task_review=report, task={**s["task"], "state": report["outcome"]}
            )
        return dict(gap_review=report)

    def nodes(self, core, checks):
        return [
            ("snapshot", snapshot, "冻结本单证据"),
            ("merge_history", memory.merge, "合并历史证据"),
            ("collect_history", cycles.collect_history, "合并上轮原始证据"),
            ("resolve_primary", resolve_primary, "核查主攻关系"),
            ("verify_primary", verify_primary, "人工核实主攻联系人"),
            *core,
            ("confirm", confirm, "确认六维草稿"),
            ("role_review", role_review, "人工核实角色"),
            ("recheck", recheck, "复算前核查"),
            ("select", select_gap, "选择主 GAP"),
            ("plan_edit", edit_plan, "修订行动计划"),
            ("dispatch", dispatch, "下发任务快照"),
            ("feedback_form", feedback, "执行反馈"),
            ("evidence_form", collect, "选择成果证据"),
            checks[0],
            ("task_confirm", task_confirm, "确认任务完成"),
            checks[1],
            ("gap_close", gap_close, "确认关闭差距"),
            ("finish", finish, "本轮结论"),
        ]

    def connect(self, g):
        for a, b in [
            (START, "snapshot"),
            ("snapshot", "merge_history"),
            ("merge_history", "collect_history"),
            ("collect_history", "resolve_primary"),
            ("resolve_primary", "identity"),
            ("recheck", "timeline"),
            ("dual", "confirm"),
            ("dispatch", "feedback_form"),
            ("task_check", "task_confirm"),
            ("gap_check", "gap_close"),
            ("finish", END),
        ]:
            g.add_edge(a, b)
        aliases = dict(
            plan="plan_edit",
            feedback="feedback_form",
            evidence="evidence_form",
            task_review="task_check",
            gap_review="gap_check",
        )
        for key, targets in {
            "verify_primary": ["identity", "finish"],
            "confirm": ["select", "finish", "role_review", "verify_primary"],
            "role_review": ["recheck", "dual", "confirm"],
            "select": [
                "plan",
                "finish",
                "feedback",
                "evidence",
                "task_confirm",
                "gap_close",
            ],
            "plan_edit": ["plan", "select", "dispatch"],
            "feedback_form": ["feedback", "plan", "evidence"],
            "evidence_form": ["task_review", "gap_review", "finish"],
            "task_confirm": ["evidence", "feedback", "gap_review"],
            "gap_close": ["evidence", "select", "finish"],
        }.items():
            g.add_conditional_edges(
                key, lambda s: s["route"], {k: aliases.get(k, k) for k in targets}
            )
        return g
