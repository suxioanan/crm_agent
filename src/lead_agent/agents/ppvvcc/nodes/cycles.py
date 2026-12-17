"""按租户和商机保存已确认的周期快照。仅使用业务库，不从模型或浏览器接受历史分值。"""

import json
import re
from copy import deepcopy

from fastapi import HTTPException

from lead_agent.agents.ppvvcc import rules
from lead_agent.agents.ppvvcc.nodes.review import check_targets
from lead_agent.agents.ppvvcc.role_profiles import digest, dt, now, scope
from lead_agent.agents.ppvvcc.schemas import check_scope, uid


def latest(db, tenant, op):
    return db.execute(
        "SELECT revision,body FROM pp_cycle_event WHERE tenant_id=? AND opportunity_id=? ORDER BY revision DESC LIMIT 1",
        (tenant, op),
    ).first()


def prepare(db, tenant, data):
    op, cust = scope(data["inputs"])
    if not op:
        if data["inputs"].get("evidence_mode") == "incremental":
            raise HTTPException(422, "增量模式需要提供商机 UUID。")
        return
    row = latest(db, tenant, op)
    prev = json.loads(row["body"]) if row else {}
    if not prev and data["inputs"].get("evidence_mode") == "incremental":
        raise HTTPException(409, "请先提交完整清单并确认一次，再使用增量模式。")
    if prev and (
        prev["customer"] != cust
        or (
            not cust
            and prev["context"]["opportunity"]["customer_name"]
            != data["inputs"]["opportunity"]["customer_name"]
        )
    ):
        raise HTTPException(409, "同一商机的客户标识不一致，请核对客户 UUID 或名称。")
    if prev and dt(data["inputs"].get("as_of") or data["started_at"]) < dt(
        prev["cutoff"]
    ):
        raise HTTPException(
            409, "分析时间早于最新确认周期，请查看历史记录或使用独立回放库。"
        )
    from lead_agent.agents.ppvvcc.adapters.yunke import head

    data["message_revision"] = head(db, tenant, op)[0]
    data["cycle_revision"] = row["revision"] if row else 0
    data["supplement"].update(
        previous=prev, cycle_model=data["model"], cycle_code=data["revision"]
    )


def check(db, tenant, data):
    op, _ = scope(data["inputs"])
    if not op:
        return
    from lead_agent.agents.ppvvcc.adapters.yunke import head as message_head

    revision, pending, _ = message_head(db, tenant, op)
    if revision != data.get("message_revision", 0):
        raise HTTPException(409, "云客有新消息，请打开最新自动复检任务。")
    if pending:
        current = {
            (r["source"], r["locator"]): r for r in data["state"].get("source_rows", [])
        }
        for key, r in pending.items():
            actual = current.get((r["source"], r["locator"]))
            if not actual or any(
                actual.get(k) != r.get(k)
                for k in (
                    "version",
                    "quote",
                    "occurred_at",
                    "role",
                    "medium",
                    "identity_key",
                )
            ):
                raise HTTPException(
                    409, "存在尚未纳入的云客消息，请打开最新自动复检任务。"
                )
    head = db.execute(
        "SELECT MAX(revision) AS rev FROM pp_cycle_event WHERE tenant_id=? AND opportunity_id=?",
        (tenant, op),
    ).first()
    if (head["rev"] or 0) != data.get("cycle_revision", 0):
        raise HTTPException(409, "本商机的评分、GAP 或计划已有新版本，请重新分析。")


def tracking(s):
    """把正在执行的任务、反馈和复核结果固定在对应 GAP 上。"""
    rows = deepcopy(s["gaps"])
    for g in rows:
        task = s.get("task") or {}
        if task and task["snapshot"]["gap_id"] == g["id"]:
            g.pop("latest_review", None)
            g["tracking"] = {
                k: s.get(k) or {}
                for k in ("task", "feedback", "task_review", "gap_review")
            }
    return rows


def persist(db, tenant, jid, data, status):
    op, cust = scope(data["inputs"])
    s = data.get("state", {})
    if not op or not s.get("confirmed") or status not in ("WAITING", "COMPLETED"):
        return
    check(db, tenant, data)
    rev = data["cycle_revision"] + 1
    gaps = tracking(s)
    stamp = now()
    summary = dict(
        revision=rev,
        job=jid,
        analysis_id=s["analysis_id"],
        at=stamp,
        node=data["pending"][0]["node"] if status == "WAITING" else "finish",
        scores={d["key"]: d["score"] for d in s["analysis"]["dimensions"]},
        gaps=[
            dict(
                id=g["id"],
                title=g["title"],
                state=g["state"],
                plan=(g.get("plan") or {}).get("revision"),
                task=(g.get("tracking") or {}).get("task", {}).get("state"),
            )
            for g in gaps
        ],
    )
    body = dict(
        revision=rev,
        customer=cust,
        cutoff=s.get("as_of") or data["started_at"],
        job=jid,
        **{
            k: s[k]
            for k in (
                "analysis_id",
                "analysis",
                "events",
                "refs",
                "raw",
                "cycle_model",
                "cycle_code",
                "context",
                "source_rows",
                "gaps",
                "delta",
                "baseline",
            )
        },
    )
    body["contact_review"] = s.get("contact_review", {})
    body["bindings"] = s.get("bindings", [])
    body["load_archive"] = s.get("load_archive", False)
    body["gaps"] = gaps
    body["control"] = s.get("control")
    body["fingerprint"] = s["signature"]
    db.execute(
        """INSERT INTO pp_cycle_event(tenant_id,opportunity_id,revision,job_id,created,summary,body)
    VALUES(?,?,?,?,?,?,?)""",
        (
            tenant,
            op,
            rev,
            jid,
            stamp,
            json.dumps(summary, ensure_ascii=False),
            json.dumps(body, ensure_ascii=False),
        ),
    )
    db.execute(
        "UPDATE pp_yunke_head SET body=? WHERE tenant_id=? AND opportunity_id=?",
        ("{}", tenant, op),
    )
    data["cycle_revision"] = rev


def install(app, tenant):
    @app.get("/api/pp-cycles/{op}")
    def history(op: str):
        with app.state.agent.repository.connect() as db:
            return [
                json.loads(r["summary"])
                for r in db.execute(
                    "SELECT summary FROM pp_cycle_event WHERE tenant_id=? AND opportunity_id=? ORDER BY revision DESC LIMIT 100",
                    (tenant, op),
                )
            ]


def key(r):
    if r.get("locator"):
        return digest(r["source"], r["locator"])
    return digest(
        r["source"], r["occurred_at"], r["quote"], r.get("identity_key"), r["speaker"]
    )


def collect_history(s):
    """重用同来源活动的内部编号。增量模式只补回上周期原始输入，重新匹配角色与有效期。"""
    prev = s.get("previous") or {}
    ctx = deepcopy(s["context"])
    if (
        prev
        and not s["primary_contact"].get("id")
        and ctx["primary_contact"]["name"] == prev["context"]["primary_contact"]["name"]
    ):
        ctx["primary_contact"]["id"] = prev["context"]["primary_contact"]["id"]
    prior = prev.get("source_rows", [])
    by_key = {key(r): r for r in prior}
    by_id = {r["id"]: r for r in prior}
    explicit = {
        r.get("id")
        for r in s["evidence"]
        + s.get("history", [])
        + s.get("archive", {}).get("records", [])
    }
    memory = deepcopy(s["memory"])
    seen = set()
    for r in ctx["evidence"]:
        old = by_id.get(r["id"]) or by_key.get(key(r))
        if old and r["id"] not in explicit:
            r["id"] = old["id"]
        if old and r["version"] < old["version"]:
            memory["holds"].append("检测到活动版本回退，请核对最新记录。")
        if r["id"] in seen:
            memory["holds"].append("来源定位冲突，请去重后重新提交。")
        seen.add(r["id"])
    extra = []
    if s.get("evidence_mode") == "incremental":
        current = {key(r) for r in ctx["evidence"]}
        extra = [r for r in prior if r["id"] not in seen and key(r) not in current]
        for row in extra:
            try:
                from lead_agent.agents.ppvvcc.schemas import Fact

                check_scope(Fact.model_validate(row), ctx["opportunity"])
            except ValueError:
                memory["holds"].append("历史证据归属发生变化，请按新范围提交完整清单。")
                extra = []
                break
        if (
            len(extra) + len(seen) > 150
            or sum(len(r["quote"]) for r in extra + ctx["evidence"]) > 80000
        ):
            memory["holds"].append("增量超过窗口，请提交最新完整活动清单。")
            extra = []
        ctx["evidence"] = sorted(
            ctx["evidence"] + extra, key=lambda x: dt(x["occurred_at"]), reverse=True
        )
    memory["cycle_added"] = len(extra)
    return dict(
        context=ctx,
        source_rows=ctx["evidence"],
        memory=memory,
        versions={r["id"]: r["version"] for r in ctx["evidence"]},
    )


def compare(s):
    prev = s.get("previous") or {}
    ctx = s["context"]
    rows = ctx["evidence"]
    op = ctx["opportunity"]
    baseline = digest(
        op, ctx["primary_contact"], s.get("cycle_code"), s.get("cycle_model")
    )
    old = {r["id"]: r for r in prev.get("context", {}).get("evidence", [])}
    current = {r["id"]: r for r in rows}
    added = [k for k in current if k not in old]
    changed = [k for k in current if k in old and old[k] != current[k]]
    removed = [k for k in old if k not in current]
    control = s.get("control")
    prior = prev.get("control")
    if (
        not control
        and prior
        and prev["baseline"] == baseline
        and not changed
        and not removed
        and not s["audit"]["holds"]
        and not added
        and any(
            d["key"] == "C1" and d["score"] is not None
            for d in prev["analysis"]["dimensions"]
        )
    ):
        control = prior
    signature = digest(baseline, rows, control)
    return dict(
        control=control,
        baseline=baseline,
        signature=signature,
        delta=dict(
            revision=prev.get("revision", 0),
            job=prev.get("job"),
            enabled=bool(s["opportunity"].get("id")),
            unchanged=bool(
                prev and signature == prev["fingerprint"] and not s["audit"]["holds"]
            ),
            scope_changed=bool(prev and prev["baseline"] != baseline),
            added=added,
            changed=changed,
            removed=removed,
            carried=s["memory"]["cycle_added"],
            inherited=[],
            reviews=[],
            retained=[],
            closed=[],
            new_gaps=[],
        ),
    )


def extract(model, s):
    if s["delta"]["unchanged"]:
        return dict(events=s["previous"]["events"], refs=s["previous"]["refs"])
    return rules.extract(model, s)


def plan(model, s):
    if s["delta"]["unchanged"] and not s.get("role_decisions"):
        return dict(raw={**s["previous"]["raw"], "dimensions": s["scored"]})
    return rules.propose(model, s)


def inherit(s):
    """只继承已确认且原始引用仍有效的评分。更正、反证、阶段或角色变化触发重新判断。"""
    delta = deepcopy(s["delta"])
    scored = deepcopy(s["scored"])
    prev = s.get("previous") or {}
    if not prev:
        return dict(delta=delta)
    old = {d["key"]: d for d in prev["analysis"]["dimensions"]}
    reverse = {v: k for k, v in s["refs"].items()}
    invalid = set(delta["changed"] + delta["removed"])
    affected = {
        e["dimension"] for e in s["verified"] if e["kind"] in ("conflict", "mismatch")
    }
    negative = any(
        re.search(
            "撤销|不再|作废|取消|不同意|否决|推翻|停止采购|拒绝|暂不推进", r["quote"]
        )
        for r in s["context"]["evidence"]
        if r["id"] in delta["added"]
    )
    for d in scored:
        before = old[d["key"]]
        ids = before["evidence_ids"]
        if (
            before["score"] is None
            or negative
            or delta["scope_changed"]
            or s["audit"]["holds"]
            or s.get("role_decisions")
            or not ids
            or d["key"] in affected
            or any(
                x not in reverse
                or x in invalid
                or s["trust"][reverse[x]]["level"] == "D"
                for x in ids
            )
        ):
            continue
        if d["key"] == "C1" and (
            not s.get("control") or prev.get("control") != s["control"]
        ):
            continue
        if d["score"] is not None and d["score"] != before["score"]:
            continue
        if d["score"] is None and (delta["changed"] or delta["removed"]):
            continue
        if d["score"] is None and any(
            e["dimension"] == d["key"] and s["refs"].get(e["ref"]) in delta["added"]
            for e in s["verified"]
        ):
            continue
        if d["score"] is not None and set(d["evidence_ids"]) != {
            reverse[x] for x in ids
        }:
            continue
        d.update(
            score=before["score"],
            evidence_ids=[reverse[x] for x in ids],
            reason=re.sub(
                r"\bE\d+\b",
                lambda m: reverse.get(prev["refs"].get(m[0]), "原记录"),
                before["reason"],
            ),
        )
        delta["inherited"].append(d["key"])
    return dict(scored=scored, delta=delta)


def same_gap(g, candidate):
    """避免只按维度合并，允许同维度的多个不同目标。"""
    if g["dimension"] != candidate["dimension"]:
        return False
    a, b = set(g["evidence_ids"]), set(candidate["evidence_ids"])
    if g["title"] == candidate["title"] and (
        a & b or g["criteria"] == candidate["criteria"]
    ):
        return True
    return bool(a and b and a == b and g["criteria"] == candidate["criteria"])


def reconcile(s):
    prev = s.get("previous") or {}
    delta = deepcopy(s["delta"])
    archive = deepcopy(prev.get("gaps", []))
    analysis = deepcopy(s["analysis"])
    old_scores = {
        d["key"]: d["score"] for d in prev.get("analysis", {}).get("dimensions", [])
    }
    delta["scores"] = [
        dict(key=d["key"], before=old_scores.get(d["key"]), after=d["score"])
        for d in analysis["dimensions"]
    ]
    delta["inherited"] = [
        x["key"]
        for x in delta["scores"]
        if x["key"] in delta["inherited"] and x["before"] == x["after"]
    ]
    for item in archive:
        delta["closed" if item["state"] == "closed" else "retained"].append(item["id"])
    fresh = []
    for g in analysis["gaps"]:
        if any(
            same_gap(item, g)
            and (
                item["state"] == "open"
                or not set(g["evidence_ids"]).intersection(
                    delta["added"] + delta["changed"]
                )
            )
            for item in archive
        ):
            continue
        fresh.append(g)
    delta["new_gaps"] = [g["title"] for g in fresh]
    opened = [g for g in archive if g["state"] == "open"]
    analysis["gaps"] = opened + fresh
    return dict(analysis=analysis, delta=delta, archive_gaps=archive)


def commit_gaps(s):
    """继承原 GAP、计划和任务标识。关闭记录保留但不再可选。"""
    gaps = deepcopy(s["archive_gaps"])
    index = max((g["number"] for g in gaps), default=0)
    for item in s["analysis"]["gaps"]:
        if item.get("id"):
            continue
        index += 1
        g = dict(
            **deepcopy(item),
            id=uid(),
            number=index,
            state="open",
            is_primary=False,
            analysis_id=s["analysis_id"],
        )
        if g.get("plan"):
            g["plan"].update(
                id=uid(),
                revision=1,
                state="draft",
                contact_id=s["context"]["primary_contact"]["id"],
                gap_id=g["id"],
            )
        gaps.append(g)
    opened = [g for g in gaps if g["state"] == "open"]
    primary = next(
        (g for g in opened if g["is_primary"]), opened[0] if opened else None
    )
    if primary:
        primary["is_primary"] = True
    return dict(
        confirmed=True,
        gaps=gaps,
        primary=primary["id"] if primary else "",
        route="select" if opened else "finish",
    )


def revalidate(model, s):
    """逐条复检历史开放项。任务交付条件与 GAP 目标独立核对，只产生建议。"""
    delta = deepcopy(s["delta"])
    archive = deepcopy(s["archive_gaps"])
    if not archive or s["audit"]["holds"]:
        return dict(delta=delta)
    changed = set(delta["added"] + delta["changed"])
    affected = set(delta["changed"] + delta["removed"])
    rows = [r for r in s["context"]["evidence"] if r["id"] in changed]
    trusted = {t["evidence_id"] for t in s["trust"].values() if t["level"] == "A"}
    incoming = rows
    for g in archive:
        if g["state"] != "open":
            closure_refs = set(g.get("closure", {}).get("matched_evidence_ids", []))
            if closure_refs & affected:
                delta["reviews"].append(
                    dict(
                        id=g["id"],
                        title=g["title"],
                        checked=0,
                        warning="已关闭 GAP 的依据有变动，请人工核对是否需要重新立项。",
                    )
                )
            continue
        track = g.get("tracking", {})
        task = track.get("task") or {}
        plan = g.get("plan") or {}
        old_refs = set(g["evidence_ids"])
        partial = set()
        for key in ("task_review", "gap_review"):
            previous = g.get("latest_review", {}).get(key) or track.get(key, {})
            old_refs.update(previous.get("versions", {}))
            partial.update(previous.get("matched_evidence_ids", []))
        rows = incoming + [
            r for r in s["context"]["evidence"] if r["id"] in partial - changed
        ]
        overflow = len(rows) > 50 or sum(len(r["quote"]) for r in rows) > 30000
        if not incoming and not (old_refs & affected or delta["scope_changed"]):
            continue
        report = dict(
            id=g["id"],
            title=g["title"],
            plan_revision=plan.get("revision"),
            checked=len(rows),
        )
        if old_refs & affected or delta["scope_changed"]:
            report["warning"] = (
                "原始证据、阶段、联系人或规则发生变化，请重新核实计划及验收依据。"
            )
        if overflow:
            report["warning"] = "复检证据超过单次容量，请按目标选取关键证据后人工复检。"
        targets = {}
        if task and task["state"] not in ("done", "superseded"):
            targets["task_review"] = task["snapshot"]
        targets["gap_review"] = g
        report.update(
            check_targets(
                model,
                s["context"]["opportunity"],
                rows,
                targets,
                trusted,
                reason=None if incoming else report["warning"],
                warning=report.get("warning"),
            )
        )
        g["latest_review"] = report
        delta["reviews"].append(report)
    return dict(
        delta=delta,
        archive_gaps=archive,
        analysis={
            **s["analysis"],
            "gaps": [g for g in archive if g["state"] == "open"]
            + [g for g in s["analysis"]["gaps"] if not g.get("id")],
        },
    )


def resume_gap(s, g):
    """继续已下发任务，不重复派发。复检合格后仍需独立人工确认。"""
    tr = deepcopy(g.get("tracking", {}))
    task = tr.get("task")
    plan = g.get("plan")
    if not task or not plan or task["state"] == "superseded":
        return {"route": "plan"}
    if task["source_id"] != plan["id"] or task["source_revision"] != plan["revision"]:
        raise ValueError("计划和在途任务版本冲突")
    if plan["contact_id"] != s["context"]["primary_contact"]["id"]:
        return dict(route="plan", task={**task, "state": "superseded"}, plan=plan)
    done = task["state"] == "done"
    key = "gap_review" if done else "task_review"
    route = "gap_close" if done else "task_confirm"
    check = g.get("latest_review", {}).get(key)
    if check:
        if not done:
            tr["task"] = {**task, "state": check["outcome"]}
            tr["gap_review"] = g["latest_review"]["gap_review"]
        prior = tr.get("feedback", {})
        rows = [
            r for r in s["context"]["evidence"] if r["id"] in check.get("versions", {})
        ]
        tr.update(
            feedback={
                **prior,
                "note": prior.get("note", "本轮新增证据"),
                "choice": "obtained",
                "dynamic": True,
                "evidence": rows,
                "versions": check.get("versions", {}),
            }
        )
        tr[key] = check
    elif not tr.get(key):
        route = (
            "evidence"
            if done or tr.get("feedback", {}).get("choice") == "obtained"
            else "feedback"
        )
    return dict(**tr, plan=plan, route=route)
