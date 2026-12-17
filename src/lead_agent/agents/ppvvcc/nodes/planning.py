"""主 GAP 选择、计划修订、模拟派单及反馈。"""

from lead_agent.agents.ppvvcc.nodes import cycles
from lead_agent.agents.ppvvcc.nodes.forms import ask, choice
from lead_agent.agents.ppvvcc.schemas import (
    Plan,
    uid,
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
        dict(
            selection={
                **choice("主 GAP", [*labels, "保留开放项并结束调试"]),
                "default": next(
                    (k for k, v in labels.items() if v == s.get("primary")),
                    next(iter(labels)),
                ),
            }
        ),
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
        dict(task=t, review=retry, prior_note=s.get("feedback", {}).get("note")),
        dict(
            choice=choice("执行结果", options),
            note={
                "type": "string",
                "title": "执行说明",
                "maxLength": 2000,
                "x-optional": True,
                "x-show-if": {"choice": ["未完成", "暂缓"]},
                "x-required-visible": True,
                "x-placeholder": "请说明本次未完成或暂缓的原因",
            },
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
    result = dict(id=uid(), choice=value, note=answer.get("note", "").strip())
    if s.get("feedback", {}).get("evidence"):
        result["evidence"] = s["feedback"]["evidence"]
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
