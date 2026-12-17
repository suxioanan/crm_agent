"""成果录入、任务与 GAP 的人工验收及本轮结论。"""

from lead_agent.agents.ppvvcc.nodes.forms import ask, choice
from lead_agent.agents.ppvvcc.nodes.planning import current, update_plan
from lead_agent.agents.ppvvcc.schemas import (
    Fact,
    facts,
)


def evidence_schema(s):
    """预填本单归属。发言人须显式选取，角色只复用同一 ID 的一致、已核实证据。"""
    schema = Fact.model_json_schema()
    props = schema["properties"]
    for key in ("summary", "active", "can_correct", "revision"):
        props.pop(key, None)
    op = s["context"]["opportunity"]
    for k, source in (
        ("project_name", "name"),
        ("customer_name", "customer_name"),
        ("product", "product"),
        ("opportunity_id", "id"),
    ):
        if op.get(source) and (source != "id" or s["opportunity"].get("id")):
            props[k]["default"] = op[source]
    basic = ["quote", "speaker", "role", "source", "medium", "occurred_at", "written"]
    for key in props.keys() - set(basic):
        props[key]["x-advanced"] = True
    props["quote"]["x-placeholder"] = "粘贴本次收到的原话，执行说明不能替代客户回复"
    props["role"]["description"] = "仅选已核实的身份。未核实的回复不能单独通过验收。"
    props["source"]["x-explicit"] = True
    schema["properties"] = {**{k: props[k] for k in basic}, **props}
    contact = s["context"]["primary_contact"]
    names = {
        r["id"]: r["name"] for r in s["contact_review"]["candidates"] if not r["later"]
    }
    if contact["verified"] and s["primary_contact"].get("id"):
        names[contact["id"]] = contact["name"]
    roles = {}
    trusted = {t["evidence_id"] for t in s["trust"].values() if t["level"] == "A"}
    for row in s["context"]["evidence"]:
        cid = row.get("author_contact_id")
        if not cid or row["role"] == "sales":
            continue
        names.setdefault(cid, row.get("speaker") or "联系人")
        roles.setdefault(cid, set()).add(
            row["role"] if row["id"] in trusted else "unknown"
        )
    presets = []
    for cid, name in names.items():
        values = roles.get(cid, set())
        role = next(iter(values)) if len(values) == 1 else "unknown"
        presets.append(
            dict(
                label=f"{name} · {cid[:8]} · " + props["role"]["x-enum-labels"][role],
                values=dict(
                    speaker=name, author_contact_id=cid, role=role, identity_key=None
                ),
            )
        )
    if contact["verified"] and not s["primary_contact"].get("id"):
        presets.append(
            dict(
                label=contact["name"] + " · 仅填姓名",
                values=dict(
                    speaker=contact["name"],
                    role="unknown",
                    author_contact_id=None,
                    identity_key=None,
                ),
            )
        )
    if presets:
        schema["x-presets"] = presets
        schema["x-preset-title"] = "从本单选择发言人"
        schema["x-clear-on-edit"] = {
            "speaker": {
                "author_contact_id": None,
                "identity_key": None,
                "role": "unknown",
            }
        }
    return schema


def collect(s):
    """选择本次复检所需活动。支持多条证据，补充时可保留已有材料。"""
    gap_mode = s["task"]["state"] == "done"
    prior = s["feedback"].get("evidence", [])
    schema = evidence_schema(s)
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
                **(
                    {
                        "default": prior,
                        "x-preserve": {
                            "key": "id",
                            "fields": ["speaker", "occurred_at", "quote"],
                        },
                        "description": "已有证据会一起复检。新回复请添加一项，无关记录可移除。",
                    }
                    if prior
                    else {}
                ),
            )
        },
        exit_action="保留开放项并结束调试",
    )
    if answer.get("action") == "保留开放项并结束调试":
        return dict(route="finish")
    rows = facts(answer["evidence"], s["context"]["opportunity"]["id"])
    return dict(
        feedback={
            **s["feedback"],
            "note": s["feedback"].get("note") or "已提交沟通证据，详见原文。",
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
