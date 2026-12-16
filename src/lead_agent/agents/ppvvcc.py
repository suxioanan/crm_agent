"""COS V2 商机作战室。确认、下发、任务验收与 GAP 关闭分别中断，所有写入限于本地调试线程。"""

import json
from pathlib import Path

from langgraph.graph import END, START
from langgraph.types import interrupt

from lead_agent import (
    cos_workroom,
    review_dates,
    role_profiles,
    workroom_graph,
    workroom_review,
)
from lead_agent import workroom_cycles as cycles
from lead_agent import workroom_memory as memory
from lead_agent import workroom_rules as rules
from lead_agent import workroom_verification as verification
from lead_agent.agent_registry import BaseAgent, register_agent
from lead_agent.cos_workroom import (
    DTO,
    SCALES,
    Case,
    Fact,
    Plan,
    check_scope,
    facts,
    snapshot,
    uid,
)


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


def resolve_primary(s):
    """仅唯一且在截止时间内的主攻关系可补位，其余只展示来源和登记时间。"""
    from datetime import datetime, timezone

    from lead_agent.workroom_memory import dt

    ctx = s["context"]
    c = ctx["primary_contact"]
    cutoff = dt(s["as_of"]) if s.get("as_of") else datetime.now(timezone.utc)
    rows = [
        {**r, "later": dt(r["registered_at"]) > cutoff}
        for r in s.get("contact_candidates", [])
    ]
    eligible = [r for r in rows if not r["later"] and r["source"] == "primary"]
    missing = not c["verified"] or rules.has(
        c["name"], "未核实|占位|待确认|未知|未指定"
    )
    conflict = len(eligible) > 1 or any(
        s["primary_contact"].get("id") and c["id"] != r["id"] for r in eligible
    )
    reason = "沿用输入联系人"
    if not eligible and any(
        r["later"]
        and r["source"] == "primary"
        and (r["id"] == c["id"] or not s["primary_contact"].get("id"))
        for r in rows
    ):
        c = {**c, "verified": False}
        reason = "主攻关系登记晚于截止时间，须补充当时的独立依据"
    elif conflict:
        c = {**c, "verified": False}
        reason = "主攻关系冲突，请人工核对"
    elif missing and eligible:
        r = eligible[0]
        c = dict(name=r["name"], id=r["id"], verified=True)
        reason = "截止时间内唯一已确认主攻关系"
    elif missing:
        reason = "缺少已核实主攻关系，需人工补充依据"
    return dict(
        context={**ctx, "primary_contact": c},
        contact_review=dict(candidates=rows, reason=reason),
    )


def verify_primary(s):
    """销售须另行给出核实依据。不会同时提升沟通发言人的角色。"""
    answer = ask(
        "核实本商机主攻联系人",
        dict(contact_review=s["contact_review"]),
        {
            "contact": dict(
                type="string",
                title="已核实联系人 UUID",
                pattern="^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$",
            ),
            "name": dict(type="string", title="已核实姓名", minLength=1, maxLength=100),
            "basis": dict(
                type="string",
                title="截至分析日已担任主攻联系人的依据（不能仅凭参与、称呼或后补关系）",
                minLength=5,
                maxLength=500,
            ),
        },
    )
    c = dict(name=answer["name"].strip(), id=answer["contact"], verified=True)
    return dict(
        primary_contact=c,
        context={**s["context"], "primary_contact": c, "evidence": s["source_rows"]},
        contact_review={
            **s["contact_review"],
            "reason": "人工核实",
            "basis": answer["basis"],
        },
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
            contact_review=s["contact_review"],
            audit=s["audit"],
            verification=s["verification"],
            delta=s["delta"],
            dimensions=analysis["dimensions"],
            total=s["total"],
            gaps=analysis["gaps"],
        ),
        {
            "action": choice(
                "请核对阶段、周期、主攻联系人和证据版本",
                ["保留草稿"]
                + (
                    ["核实主攻联系人"]
                    if "主攻联系人未核实，请核实后重新分析。" in s["audit"]["holds"]
                    else []
                )
                + ([] if s["audit"]["holds"] else ["确认当前快照"])
                + (
                    ["复核业务角色"]
                    if s["verification"]["roles"] and not s["audit"]["holds"]
                    else []
                )
                + ["资料已变更，停止本轮"],
            )
        },
    )
    if answer["action"] == "核实主攻联系人":
        return dict(route="verify_primary")
    if answer["action"] == "复核业务角色":
        return dict(route="role_review")
    if s["audit"]["holds"] or answer["action"] != "确认当前快照":
        return dict(
            route="finish",
            confirmed=False,
            gaps=[],
            primary="",
            result={"status": answer["action"]},
        )
    return cycles.commit_gaps(s)


def role_review(s):
    """按建议逐组核对原话与历史主体。只核实角色，不允许客户端直接指定分数。"""
    choices = {p["key"]: p for p in s["verification"]["roles"]}
    result = ask(
        "复核业务角色",
        dict(verification=s["verification"]),
        dict(
            key=choice("选择建议编号", list(choices)),
            outcome=choice(
                "处理方式", ["返回草稿", "驳回建议", "确认支持者", "确认权力支持者"]
            ),
            contact=dict(
                type="string",
                title="核实后的联系人 UUID（返回或驳回填 -）",
                default="-",
                maxLength=36,
            ),
            reason=dict(
                type="string",
                title="核实依据或驳回原因（返回时填 -）",
                default="-",
                maxLength=300,
            ),
        ),
    )
    if result["outcome"] == "返回草稿":
        return dict(route="confirm")
    item = choices[result["key"]]
    role = {"确认支持者": "supporter", "确认权力支持者": "power_supporter"}.get(
        result["outcome"]
    )
    log = dict(
        **result,
        refs=item["refs"],
        suggested=item["role"],
        actions=item["actions"],
        evidence=[
            dict(id=s["refs"][ref], version=s["versions"][s["refs"][ref]])
            for ref in item["refs"]
        ],
    )
    decisions = s.get("role_decisions", []) + [log]
    if not role:
        remaining = [x for x in s["proposals"] if x["key"] != item["key"]]
        return dict(role_decisions=decisions, proposals=remaining, route="dual")
    ctx = s["context"]
    rows = [dict(r) for r in ctx["evidence"]]
    events = list(s["events"])
    mapping = [m for m in s["memory"]["mapping"] if m["ref"] not in item["refs"]]
    for ref in item["refs"]:
        r = rows[rules.idx(ref) - 1]
        r.update(author_contact_id=result["contact"], role=role)
        mapping.append(
            dict(
                ref=ref,
                status="confirmed",
                contact_id=result["contact"],
                role=role,
                basis=[result["reason"]],
            )
        )
        for fact in verification.extra_events(ref, r):
            if fact not in events:
                events.append(fact)
    counts = dict(s["memory"]["identity"])
    for ref in item["refs"]:
        previous = next(
            (m["status"] for m in s["memory"]["mapping"] if m["ref"] == ref), "unknown"
        )
        counts[previous] = counts.get(previous, 1) - 1
        counts["confirmed"] = counts.get("confirmed", 0) + 1
    return dict(
        context={**ctx, "evidence": rows},
        memory={
            **s["memory"],
            "mapping": mapping,
            "identity": {k: v for k, v in counts.items() if v},
        },
        events=events,
        role_decisions=decisions,
        route="recheck",
    )


def recheck(s):
    """人工核实后沿用冻结的事实和版本，清空旧的核查提示并重新定档。"""
    return rules.coverage(s)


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
    g = next(item for item in rows if item["id"] == key)
    return dict(
        primary=key,
        gaps=[{**item, "is_primary": item["id"] == key} for item in s["gaps"]],
        **{
            "feedback": {},
            "task_review": {},
            "gap_review": {},
            "task": {},
            **cycles.resume_gap(s, g),
        },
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
    changed = (
        draft.get("contact_id") != contact["id"]
        or draft.get("revising")
        or any(draft.get(k) != v for k, v in values.items())
    )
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
        feedback={},
        task_review={},
        gap_review={},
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
            "dynamic": False,
            "evidence": rows,
            "versions": {x["id"]: x["version"] for x in rows},
        },
        route="gap_review" if gap_mode else "task_review",
    )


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
            verification=s["verification"],
            delta=s["delta"],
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
    description="本地业务模拟 · 共享正式推理核心，另含联系人复核、跨周期追踪、人工确认和模拟派单。",
    input_schema=Case,
    output_schema=Result,
)
class WorkroomAgent(BaseAgent):
    uses_model = True
    requires_model = True
    revision_modules = (
        review_dates,
        cycles,
        workroom_graph,
        workroom_review,
        rules,
        memory,
        cos_workroom,
        verification,
        role_profiles,
    )
    prepare_context = staticmethod(memory.prepare)

    @staticmethod
    def validate_reply(node, answer, state):
        # 在恢复前拒绝错误表单，保留原检查点供销售更正。
        if node == "verify_primary":
            if (
                not int(answer["contact"].replace("-", ""), 16)
                or len(answer["basis"].strip()) < 5
                or not answer["name"].strip()
                or rules.has(answer["name"], "未核实|占位|待确认|未知|未指定")
            ):
                raise ValueError("请补充真实联系人和核实依据")
            if any(
                r["id"] == answer["contact"] and r["name"] != answer["name"].strip()
                for r in state["contact_review"]["candidates"]
            ):
                raise ValueError("所填姓名与候选人编号不一致")
        if node == "role_review" and answer["outcome"] != "返回草稿":
            from uuid import UUID

            if answer["reason"].strip() in ("", "-"):
                raise ValueError("请说明核实或驳回依据")
            if answer["outcome"] != "驳回建议":
                p = next(
                    x
                    for x in state["verification"]["roles"]
                    if x["key"] == answer["key"]
                )
                if not p["role"] or (
                    answer["outcome"] == "确认权力支持者"
                    and p["role"] != "power_supporter"
                ):
                    raise ValueError(
                        "无对应角色证据，不能升级。请补充核实材料后重新分析"
                    )
                cid = answer["contact"]
                if not rules.has(cid, r"^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$"):
                    raise ValueError("请填写已核实的联系人 UUID，不允许凭称呼推断。")
                if (
                    str(UUID(cid)) != cid
                    or UUID(cid).int == 0
                    or (p["contact_id"] and cid != p["contact_id"])
                ):
                    raise ValueError("需填写与原映射一致的非空联系人 UUID")
                if any(
                    r.get("author_contact_id") == cid
                    and r["role"]
                    not in (
                        "unknown",
                        (
                            "supporter"
                            if answer["outcome"] == "确认支持者"
                            else "power_supporter"
                        ),
                    )
                    for r in state["context"]["evidence"]
                ):
                    raise ValueError("与已有项目角色冲突，请核对原始映射")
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

    graph_source = staticmethod(workroom_graph.build_graph)

    def build_graph(self):
        return workroom_graph.build_graph(self.model, MockAdapter())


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
        review = workroom_graph.review_window(s, rows)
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
            ("verify_primary", "identity"),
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
            "evidence_form": ["task_review", "gap_review"],
            "task_confirm": ["evidence", "feedback", "gap_review"],
            "gap_close": ["evidence", "select", "finish"],
        }.items():
            g.add_conditional_edges(
                key, lambda s: s["route"], {k: aliases.get(k, k) for k in targets}
            )
        return g
