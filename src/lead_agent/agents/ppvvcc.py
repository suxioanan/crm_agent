"""COS V2 商机作战室。确认、下发、任务验收与 GAP 关闭分别中断，所有写入限于本地调试线程。"""

import json
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from lead_agent import workroom_rules as rules
from lead_agent.agent_registry import BaseAgent, register_agent
from lead_agent.cos_workroom import (
    DTO,
    SCALES,
    Case,
    Fact,
    Plan,
    Review,
    check_scope,
    facts,
    infer,
    references,
    snapshot,
    uid,
)


class State(TypedDict, total=False):
    opportunity: dict
    primary_contact: dict
    evidence: list
    history: list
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


class Result(DTO):
    result: dict


def choice(title, options):
    return dict(type="string", title=title, enum=options)


def ask(title, body, fields):
    """交互表单由 Python 描述，恢复前由通用调试接口按 Schema 验证。"""
    return interrupt(
        dict(title=title, **body),
        response_schema=dict(
            type="object",
            properties=fields,
            required=[k for k in fields if k != "fallback"],
            additionalProperties=False,
        ),
    )


def confirm(s):
    """查看本轮六维与候选 GAP。确认后开放全部 GAP，按返回顺序设置首项为主差距。"""
    analysis = s["analysis"]
    ctx = s["context"]
    answer = ask(
        "确认最新 PPVVCC 草稿",
        dict(
            opportunity=ctx["opportunity"],
            contact=ctx["primary_contact"],
            audit=s["audit"],
            dimensions=analysis["dimensions"],
            total=s["total"],
            gaps=analysis["gaps"],
        ),
        {
            "action": choice(
                "请核对阶段、周期、主攻联系人和证据版本",
                ["保留草稿"]
                + ([] if s["audit"]["holds"] else ["确认当前快照"])
                + ["资料已变更，停止本轮"],
            )
        },
    )
    if s["audit"]["holds"] or answer["action"] != "确认当前快照":
        return dict(
            route="finish",
            confirmed=False,
            gaps=[],
            primary="",
            result={"status": answer["action"]},
        )
    gaps = [
        dict(
            **g,
            id=uid(),
            number=i + 1,
            state="open",
            is_primary=i == 0,
            analysis_id=s["analysis_id"],
        )
        for i, g in enumerate(analysis["gaps"])
    ]
    for g in gaps:
        if g.get("plan"):
            g["plan"].update(
                id=uid(),
                revision=1,
                state="draft",
                contact_id=ctx["primary_contact"]["id"],
                gap_id=g["id"],
            )
    return dict(
        confirmed=True,
        gaps=gaps,
        primary=gaps[0]["id"] if gaps else "",
        route="select" if gaps else "finish",
    )


def current(s):
    return next(
        g for g in s["gaps"] if g["id"] == s["primary"] and g["state"] == "open"
    )


def select_gap(s):
    """主 GAP 按独立编号选择，同一维度可以存在多项，支持保留未处理项。"""
    rows = [g for g in s["gaps"] if g["state"] == "open"]
    labels = {f"{g['number']} · {g['dimension']} · {g['title']}": g["id"] for g in rows}
    response = ask(
        "选择本次跟进的 GAP",
        dict(gaps=rows),
        dict(selection=choice("主 GAP", [*labels, "保留开放项并结束调试"])),
    )
    key = labels.get(response["selection"])
    if not key:
        return {"route": "finish"}
    return dict(
        primary=key,
        gaps=[{**g, "is_primary": g["id"] == key} for g in s["gaps"]],
        route="plan",
        feedback={},
        task_review={},
        gap_review={},
        task={},
    )


def edit_plan(s):
    """按当前 GAP 建立或修订行动计划，保留联系人、目标、通过条件与备选方案。"""
    gap = current(s)
    draft = gap.get("plan") or {}
    contact = s["context"]["primary_contact"]
    defaults = dict(
        title=gap["title"][:120],
        target=gap["target"][:2000],
        criteria=gap["criteria"][:2000],
        fallback="",
    )
    fields = {}
    for key, label in zip(
        Plan.model_fields,
        ["行动名称", "沟通目标", "任务通过条件", "备选方案"],
        strict=True,
    ):
        fields[key] = {
            **Plan.model_json_schema()["properties"][key],
            "title": label,
            "default": draft.get(key, defaults[key]),
        }
        if key != "fallback":
            fields[key]["pattern"] = r"\S"
    fields["action"] = choice("计划操作", ["保存草稿", "确认并下发", "返回选择 GAP"])
    answer = ask("核对行动计划", dict(contact=contact, gap=gap), fields)
    action = answer.pop("action")
    if action == "返回选择 GAP":
        return dict(route="select")
    values = Plan.model_validate(answer).model_dump()
    changed = draft.get("revising") or any(draft.get(k) != v for k, v in values.items())
    plan = dict(
        **values,
        id=draft.get("id") or uid(),
        revision=draft.get("revision", 0) + int(changed),
        state="draft",
        contact_id=contact["id"],
        gap_id=gap["id"],
    )
    gaps = [{**g, "plan": plan} if g["id"] == gap["id"] else g for g in s["gaps"]]
    return dict(
        plan=plan, gaps=gaps, route="dispatch" if action == "确认并下发" else "plan"
    )


def dispatch(s):
    """只下发当前草稿版本，任务保留不可变的计划快照。"""
    g = current(s)
    p = s["plan"]
    if (
        p != g["plan"]
        or p["state"] != "draft"
        or p["contact_id"] != s["context"]["primary_contact"]["id"]
    ):
        raise ValueError("联系人或计划版本已变更")
    snapshot = dict(
        gap_id=g["id"],
        gap_number=g["number"],
        dimension=g["dimension"],
        contact_id=p["contact_id"],
        contact_name=s["context"]["primary_contact"]["name"],
        target=p["target"],
        criteria=p["criteria"],
        fallback=p["fallback"],
    )
    plan = {**p, "state": "dispatched"}
    return dict(
        plan=plan,
        gaps=update_plan(s, plan),
        task=dict(
            id=uid(),
            source_type="ppvvcc",
            source_id=p["id"],
            source_revision=p["revision"],
            title=p["title"],
            snapshot=snapshot,
            state="todo",
        ),
    )


def update_plan(s, plan):
    return [{**g, "plan": plan} if g["id"] == plan["gap_id"] else g for g in s["gaps"]]


def feedback(s):
    """录入执行反馈。未完成、暂缓无需伪造证据，取得成果需提交有效活动。"""
    t = s["task"]
    if (
        t["source_revision"] != s["plan"]["revision"]
        or t["source_id"] != s["plan"]["id"]
    ):
        raise ValueError("任务计划版本不匹配")
    retry = s.get("task_review") or {}
    options = ["取得成果", "未完成", "暂缓", "修订行动计划"]
    answer = ask(
        "提交任务反馈",
        dict(task=t, review=retry),
        dict(
            choice=choice("执行结果", options),
            note=dict(
                type="string",
                title="执行说明",
                minLength=1,
                maxLength=2000,
                pattern=r"\S",
            ),
        ),
    )
    outcome = answer["choice"]
    if outcome == "修订行动计划":
        old = {**s["plan"], "state": "draft", "revising": True}
        return dict(
            route="plan",
            plan=old,
            gaps=update_plan(s, old),
            task={**t, "state": "superseded"},
            task_review={},
            gap_review={},
        )
    value = {"取得成果": "obtained", "未完成": "incomplete", "暂缓": "deferred"}[
        outcome
    ]
    result = dict(id=uid(), choice=value, note=answer["note"])
    if value == "obtained":
        return dict(feedback=result, route="evidence")
    check = dict(
        outcome="deferred" if value == "deferred" else "needs_evidence",
        summary=answer["note"],
        missing=[],
        matched_evidence_ids=[],
    )
    return dict(
        feedback=result,
        task_review=check,
        task={**t, "state": check["outcome"]},
        route="feedback",
    )


def collect(s):
    """选择本次复检所需活动。支持多条证据，补充时可保留已有材料。"""
    gap_mode = s["task"]["state"] == "done"
    prior = s["feedback"].get("evidence", [])
    schema = Fact.model_json_schema()
    for key in ("summary", "active", "can_correct", "revision"):
        schema["properties"].pop(key, None)
    prior = [{k: v for k, v in x.items() if k in schema["properties"]} for x in prior]
    answer = ask(
        "补充 GAP 证据" if gap_mode else "录入任务成果证据",
        dict(
            task=s["task"],
            gap=current(s),
            review=s.get("gap_review") if gap_mode else s.get("task_review"),
        ),
        {
            "evidence": dict(
                type="array",
                title="本单沟通活动",
                minItems=1,
                maxItems=50,
                items=schema,
                **({"default": prior} if prior else {}),
            )
        },
    )
    rows = facts(answer["evidence"], s["context"]["opportunity"]["id"])
    return dict(
        feedback={
            **s["feedback"],
            "evidence": rows,
            "versions": {x["id"]: x["version"] for x in rows},
        },
        route="gap_review" if gap_mode else "task_review",
    )


def review(model, s, kind):
    task = s["task"]
    rows = s["feedback"]["evidence"]
    payload = dict(opportunity=s["context"]["opportunity"], evidence=rows)
    if kind == "task_review":
        payload.update(
            task_id=task["id"],
            source_type=task["source_type"],
            source_revision=task["source_revision"],
            target=task["snapshot"],
            feedback={k: s["feedback"][k] for k in ("choice", "note")},
        )
    else:
        g = current(s)
        payload.update(
            gap={k: g[k] for k in ("id", "dimension", "target", "criteria")},
            note=s["feedback"]["note"],
        )
    raw, refs = infer(model, kind, payload)
    check = Review.model_validate(raw).model_dump()
    check["matched_evidence_ids"] = references(
        check["matched_evidence_ids"],
        refs,
        check["outcome"] == "ready_for_confirmation",
    )
    if check["missing"] and check["outcome"] == "ready_for_confirmation":
        check["outcome"] = "needs_evidence"
    if check["outcome"] == "ready_for_confirmation" and all(
        x["role"] == "sales" for x in rows if x["id"] in check["matched_evidence_ids"]
    ):
        check.update(
            outcome="needs_evidence", missing=["仅引用了销售自述，请补充客户侧活动。"]
        )
    check["versions"] = {x["id"]: x["version"] for x in rows}
    return check


def task_confirm(s):
    """复核任务交付并人工确认。任务完成后仍须按独立 GAP 条件复检。"""
    check = s["task_review"]
    allowed = check["outcome"] == "ready_for_confirmation"
    result = ask(
        "任务成果确认",
        dict(review=check, task=s["task"], evidence=s["feedback"]["evidence"]),
        {
            "action": choice(
                "核实当前反馈与活动版本",
                ["补充证据", "重新反馈"] + (["确认任务完成"] if allowed else []),
            )
        },
    )
    if result["action"] != "确认任务完成":
        return {"route": "evidence" if result["action"] == "补充证据" else "feedback"}
    if not allowed:
        raise ValueError("任务复检未通过")
    plan = {**s["plan"], "state": "done"}
    return dict(
        task={**s["task"], "state": "done"},
        plan=plan,
        gaps=update_plan(s, plan),
        route="gap_review",
    )


def gap_close(s):
    """关闭需独立的 GAP 复检和人工决定，关闭后按顺序提升下一条开放差距。"""
    check = s["gap_review"]
    allowed = check["outcome"] == "ready_for_confirmation" and bool(
        check["matched_evidence_ids"]
    )
    result = ask(
        "GAP 复检与关闭",
        dict(review=check, gap=current(s), evidence=s["feedback"]["evidence"]),
        {
            "action": choice(
                "核实关闭依据",
                ["补充证据", "保持开放并结束调试"] + (["确认关闭"] if allowed else []),
            )
        },
    )
    if result["action"] != "确认关闭":
        return dict(route="evidence" if result["action"] == "补充证据" else "finish")
    if not allowed:
        raise ValueError("缺少 GAP 关闭证据")
    rows = [
        {**g, "state": "closed", "closure": check, "is_primary": False}
        if g["id"] == s["primary"]
        else g
        for g in s["gaps"]
    ]
    remaining = next((g for g in rows if g["state"] == "open"), None)
    primary = remaining["id"] if remaining else ""
    return dict(
        gaps=[{**g, "is_primary": g["id"] == primary} for g in rows],
        primary=primary,
        completed=s.get("completed", [])
        + [dict(task=s["task"], review=s["task_review"], feedback=s["feedback"])],
        route="select" if remaining else "finish",
    )


def finish(s):
    """保留已确认判断、开放差距、任务成果和本轮依据。"""
    return {
        "result": dict(
            status="confirmed" if s["confirmed"] else "draft",
            decision=s.get("result", {}).get("status"),
            analysis_id=s["analysis_id"],
            analysis=s["analysis"],
            audit=s["audit"],
            versions=s["versions"],
            total=s["total"],
            gaps=s["gaps"],
            completed=s.get("completed", []),
            last_task=s.get("task"),
            last_review=s.get("gap_review"),
        )
    }


@register_agent(
    code="ppvvcc",
    name="PPVVCC Agent",
    version=2,
    category="商机攻坚",
    description="依据 COS 作战室量表分析已选沟通证据，确认六维草稿、跟进主差距，分别复检任务和 GAP。",
    input_schema=Case,
    output_schema=Result,
)
class WorkroomAgent(BaseAgent):
    uses_model = True
    requires_model = True
    revision_modules = (rules,)

    @staticmethod
    def validate_reply(node, answer, state):
        # 在恢复前拒绝错误表单，保留原检查点供销售更正。
        if node == "evidence_form":
            rows = facts(answer["evidence"], state["context"]["opportunity"]["id"])
            baseline = {e["id"]: e for e in state["context"]["evidence"]}
            for row in rows:
                check_scope(Fact.model_validate(row), state["context"]["opportunity"])
                if row["id"] in baseline and baseline[row["id"]] != row:
                    raise ValueError("原分析活动已更正，请重新核实分析快照")
        if node == "plan_edit":
            Plan.model_validate(
                {k: answer[k] for k in Plan.model_fields if k in answer}
            )

    examples = json.loads(
        Path(__file__).with_name("pp_examples.json").read_text(encoding="utf8")
    )
    rubric = SCALES

    def extract_events(self, s):
        """识别原话中的沟通事实、待办、条件与更正，不生成分数。"""
        return rules.extract(self.model, s)

    def assess(self, s):
        """只为已通过证据检查的业务阻碍生成方案。"""
        return rules.propose(self.model, s)

    def task_review(self, s):
        """只核对本版本行动计划的交付条件。"""
        check = review(self.model, s, "task_review")
        return dict(task_review=check, task={**s["task"], "state": check["outcome"]})

    def gap_review(self, s):
        """根据业务差距的目标和通过条件重新判断，不能直接沿用任务审核结果。"""
        return dict(gap_review=review(self.model, s, "gap_review"))

    def build_graph(self):
        g = StateGraph(State)
        nodes = [
            ("snapshot", snapshot, "冻结本单证据"),
            ("coverage", rules.coverage, "覆盖与角色核查"),
            ("extract_events", self.extract_events, "提取原文事实"),
            ("timeline", rules.timeline, "时间线与冲突"),
            ("score", rules.score, "按量表定档"),
            ("assess", self.assess, "阻碍与行动建议"),
            ("validate", rules.review_draft, "核验分数与引用"),
            ("confirm", confirm, "确认六维草稿"),
            ("select", select_gap, "选择主 GAP"),
            ("plan_edit", edit_plan, "修订行动计划"),
            ("dispatch", dispatch, "下发任务快照"),
            ("feedback_form", feedback, "执行反馈"),
            ("evidence_form", collect, "选择成果证据"),
            ("task_check", self.task_review, "任务复检"),
            ("task_confirm", task_confirm, "确认任务完成"),
            ("gap_check", self.gap_review, "GAP 复检"),
            ("gap_close", gap_close, "确认关闭差距"),
            ("finish", finish, "本轮结论"),
        ]
        for order, (key, fn, title) in enumerate(nodes):
            g.add_node(key, fn, metadata={"title": title, "order": order})
        for a, b in [
            (START, "snapshot"),
            ("snapshot", "coverage"),
            ("coverage", "extract_events"),
            ("extract_events", "timeline"),
            ("timeline", "score"),
            ("score", "assess"),
            ("assess", "validate"),
            ("validate", "confirm"),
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
            "confirm": ["select", "finish"],
            "select": ["plan", "finish"],
            "plan_edit": ["plan", "select", "dispatch"],
            "feedback_form": ["feedback", "plan", "evidence"],
            "evidence_form": ["task_review", "gap_review"],
            "task_confirm": ["evidence", "feedback", "gap_review"],
            "gap_close": ["evidence", "select", "finish"],
        }.items():
            g.add_conditional_edges(
                key, lambda s: s["route"], {k: aliases.get(k, k) for k in targets}
            )
        return g
