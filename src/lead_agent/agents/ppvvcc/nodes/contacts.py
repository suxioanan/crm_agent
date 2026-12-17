"""主攻关系、六维草稿及业务角色的人工复核。"""

from lead_agent.agents.ppvvcc import rules
from lead_agent.agents.ppvvcc.nodes import cycles, verification
from lead_agent.agents.ppvvcc.nodes.forms import ask, choice


def resolve_primary(s):
    """仅唯一且在截止时间内的主攻关系可补位，其余只展示来源和登记时间。"""
    from datetime import datetime, timezone

    from lead_agent.agents.ppvvcc.nodes.memory import dt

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
    candidates = [r for r in s["contact_review"]["candidates"] if not r["later"]]
    candidate = candidates[0] if len(candidates) == 1 else {}
    answer = ask(
        "核实本商机主攻联系人",
        dict(
            contact_review=s["contact_review"],
            as_of=s.get("as_of"),
            opportunity=s["context"]["opportunity"],
        ),
        {
            "contact": dict(
                type="string",
                title="已核实联系人 UUID",
                default=candidate.get("id", ""),
                format="uuid",
                pattern="^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$",
            ),
            "name": dict(
                type="string",
                title="已核实姓名",
                default=candidate.get("name", ""),
                minLength=1,
                maxLength=100,
            ),
            "basis": dict(
                type="string",
                title="截至分析日已担任主攻联系人的依据（不能仅凭参与、称呼或后补关系）",
                minLength=5,
                maxLength=500,
            ),
        },
        exit_action="保留草稿",
    )
    if answer.get("action") == "保留草稿":
        return dict(
            route="finish",
            confirmed=False,
            gaps=[],
            primary="",
            result={"status": "保留草稿"},
        )
    c = dict(name=answer["name"].strip(), id=answer["contact"], verified=True)
    return dict(
        route="identity",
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
    first = next(iter(choices))
    confirm_options = ["确认支持者", "确认权力支持者"]

    def options(item):
        return ["返回草稿", "驳回建议"] + (
            confirm_options
            if item["role"] == "power_supporter"
            else confirm_options[:1]
            if item["role"]
            else []
        )

    result = ask(
        "复核业务角色",
        dict(verification=s["verification"]),
        {
            "key": {
                **choice("选择建议编号", list(choices)),
                "default": first,
                "x-enum-labels": {
                    key: key
                    + " · "
                    + "、".join(dict.fromkeys(x["function"] for x in item["actions"]))
                    for key, item in choices.items()
                },
                "x-fill": {
                    key: dict(
                        contact=item.get("contact_id") or "", reason="", outcome=None
                    )
                    for key, item in choices.items()
                },
            },
            "outcome": {
                **choice("处理方式", ["返回草稿", "驳回建议", *confirm_options]),
                "x-options": {
                    "field": "key",
                    "values": {k: options(item) for k, item in choices.items()},
                },
            },
            "contact": {
                "type": "string",
                "title": "核实后的联系人 UUID",
                "default": choices[first].get("contact_id") or "",
                "maxLength": 36,
                "x-show-if": {"outcome": confirm_options},
                "x-optional": True,
                "x-required-visible": True,
            },
            "reason": {
                "type": "string",
                "title": "核实依据或驳回原因",
                "maxLength": 300,
                "x-widget": "textarea",
                "x-show-if": {"outcome": ["驳回建议", *confirm_options]},
                "x-optional": True,
                "x-required-visible": True,
            },
        },
    )
    result = {"contact": "-", "reason": "-", **result}
    if result["outcome"] == "驳回建议":
        result["contact"] = "-"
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
