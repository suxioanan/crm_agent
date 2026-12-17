"""统一的任务交付与 GAP 消除核验。输入是适配器选择的快照，不写业务状态。"""

from lead_agent import review_dates
from lead_agent.agents.ppvvcc.schemas import infer, references


def require_speaker(report, target, rows, approved):
    """目标指定本人确认时，模型引用中必须有该联系人的可信原话。"""
    if target.get("required_contact_id") and not any(
        r["id"] in approved
        and r["id"] in report["matched_evidence_ids"]
        and r.get("author_contact_id") == target.get("required_contact_id")
        and (
            "书面" not in target["criteria"]
            or (
                r["medium"] != "voice"
                and r["source"] != "phone"
                and r.get("written", r["source"] in ("wechat", "wecom"))
            )
        )
        for r in rows
    ):
        report["missing"].append("缺少指定联系人本人符合要求的直接答复")
        if report["outcome"] == "ready_for_confirmation":
            report["outcome"] = "needs_evidence"


def evaluate(model, op, subject, rows, kind, trusted):
    target = {k: subject[k] for k in ("target", "criteria")}
    payload = dict(
        opportunity=op,
        evidence=rows,
        note="核对本轮证据、条件和更正，不代替人工验收。",
    )
    if subject.get("required_contact_id"):
        target["required_contact_id"] = subject["required_contact_id"]
    if kind == "gap_review":
        payload["gap"] = target
    else:
        payload["target"] = target
    raw, refs = infer(model, kind, payload)
    ids = references(
        raw["matched_evidence_ids"], refs, raw["outcome"] == "ready_for_confirmation"
    )
    raw.update(matched_evidence_ids=ids, versions={r["id"]: r["version"] for r in rows})
    claims = raw.pop("dates")
    approved = {
        r["id"]: r["quote"]
        for r in rows
        if r["id"] in ids
        and r["id"] in trusted
        and (
            "书面" not in target["criteria"]
            or (
                r["medium"] != "voice"
                and r["source"] != "phone"
                and r.get("written", r["source"] in ("wechat", "wecom"))
            )
        )
        and r["role"] in ("supporter", "power_supporter")
        and r["medium"] not in ("image", "call", "reply")
        and (
            not target.get("required_contact_id")
            or r.get("author_contact_id") == target["required_contact_id"]
        )
    }
    for event in review_dates.required(target["criteria"]):
        sources = {key: approved[uid] for key, uid in refs.items() if uid in approved}
        ok, reason = review_dates.check(event, sources, claims)
        if not ok:
            raw["missing"].append(reason)
        else:
            raw.setdefault("verified_dates", {})[event] = [
                dict(
                    evidence_id=refs[c["source"]],
                    raw=c["raw"],
                    normalized=review_dates.claim_value(c),
                )
                for c in claims
                if c["event"] == event
            ]
    if raw["outcome"] == "ready_for_confirmation":
        if not approved:
            raw["missing"].append(
                "需核实客户发言人及角色，不能仅凭附件、转述或未绑定的消息验收。"
            )
        if raw["missing"]:
            raw["outcome"] = "needs_evidence"
    require_speaker(raw, subject, rows, trusted)
    return raw


def check_targets(model, op, rows, targets, trusted, *, reason=None, warning=None):
    """所有复检路径共用相同的 Prompt、证据白名单与通过条件。"""
    reports = {}
    if not rows:
        reason = reason or "缺少有效的补充证据"
    if len(rows) > 50 or sum(len(r["quote"]) for r in rows) > 30000:
        reason = "复检证据超过单次容量，请按目标选取关键证据后人工复检。"
    for kind, subject in targets.items():
        if reason:
            report = dict(
                outcome="needs_evidence",
                summary=reason,
                matched_evidence_ids=[],
                missing=[reason],
            )
        else:
            report = evaluate(model, op, subject, rows, kind, trusted)
        if warning and report["outcome"] == "ready_for_confirmation":
            report.update(
                outcome="needs_evidence", missing=[*report["missing"], warning]
            )
        reports[kind] = report
    return reports
