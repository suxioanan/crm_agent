"""PPVVCC 联系人角色台账。按租户和商机隔离，所有核实、变更和撤销只追加新版本。"""

import hashlib
import json
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, Field

from lead_agent.agents.ppvvcc.nodes.memory import dt
from lead_agent.agents.ppvvcc.schemas import DTO, Id, Text


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(*values):
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def scope(inputs):
    op = inputs["opportunity"]
    return op.get("id"), op.get("customer_id") or ""


def active(p, when):
    return (
        p["status"] == "confirmed"
        and dt(p["valid_from"]) <= when
        and (not p.get("valid_to") or when < dt(p["valid_to"]))
    )


def heads(db, tenant, op=None, cust=""):
    """用最终版决定当前状态，撤销后不能从旧记录重新取得权限。"""
    args = (tenant,)
    where = ""
    if op:
        where = " AND (p.opportunity_id=? OR (p.customer_id=? AND p.customer_id<>''))"
        args += (op, cust)
    return [
        json.loads(r["body"])
        for r in db.execute(
            """SELECT p.body FROM pp_role_event p WHERE p.tenant_id=?"""
            + where
            + """
        AND NOT EXISTS (SELECT 1 FROM pp_role_event n WHERE n.tenant_id=p.tenant_id
        AND n.profile_id=p.profile_id AND n.revision>p.revision)
        ORDER BY p.created DESC,p.profile_id""",
            args,
        )
    ]


def append(db, tenant, record):
    db.execute(
        """INSERT INTO pp_role_event(tenant_id,profile_id,revision,opportunity_id,customer_id,created,body)
                   VALUES(?,?,?,?,?,?,?)""",
        (
            tenant,
            record["profile_id"],
            record["revision"],
            record["opportunity_id"],
            record["customer_id"],
            record["created"],
            json.dumps(record, ensure_ascii=False),
        ),
    )


def aliases(row):
    return [digest(row["identity_key"])] if row.get("identity_key") else []


def anchor(row):
    return digest(
        row["locator"], row["source"], row["occurred_at"], row["quote"], row["version"]
    )


def match(p, row):
    cid = row.get("author_contact_id")
    return bool(
        (cid and p.get("contact_id") == cid)
        or set(aliases(row)).intersection(p["keys"])
    )


def snapshot(db, tenant, inputs, supplement):
    op, cust = scope(inputs)
    if not op:
        return {"profiles": []}
    rows = [
        *inputs["evidence"],
        *(
            supplement.get("previous", {}).get("source_rows", [])
            if inputs.get("evidence_mode") == "incremental"
            else []
        ),
        *inputs.get("history", []),
        *supplement.get("archive", {}).get("records", []),
    ]
    keys = {k for r in rows for k in aliases(r)}
    contacts = {r.get("author_contact_id") for r in rows}
    contacts.discard(None)
    contacts.update(
        b["contact_id"]
        for b in inputs.get("bindings", [])
        + supplement.get("archive", {}).get("bindings", [])
        if b["identity_key"]
        and digest(b["identity_key"]) in keys
        and b["method"] != "candidate"
    )
    return {
        "profiles": [
            r
            for r in heads(db, tenant, op, cust)
            if r["customer_id"] == cust
            and (r["opportunity_id"] == op or r["status"] == "confirmed")
            and (r["contact_id"] in contacts or keys.intersection(r["keys"]))
        ]
    }


def reuse(s):
    """同项目按发生日与分析日双重核实。跨项目只提供身份线索和历史角色提示。"""
    op, cust = scope(s)
    to = dt(s["as_of"]) if s.get("as_of") else datetime.now(timezone.utc)
    memory = s["memory"]
    holds = list(memory["holds"])
    mapping = list(memory["mapping"])
    counts = dict(memory["identity"])
    ctx = s["context"]
    rows = []
    audit = {
        "hits": [],
        "hints": [],
        "previous": [],
        "invalid": [],
        "suppressed": [],
        "enabled": bool(op),
    }
    for i, item in enumerate(ctx["evidence"], 1):
        r = item.copy()
        rows.append(r)
        if not op or r["role"] == "sales" or r["medium"] in ("call", "image", "reply"):
            continue
        ref = f"E{i}"
        applicable = []
        for p in s.get("profiles", []):
            if p["customer_id"] != cust or not match(p, r):
                continue
            same = p["opportunity_id"] == op
            if not same and not cust:
                continue
            meta = dict(
                ref=ref,
                profile_id=p["profile_id"],
                revision=p["revision"],
                role=p["role"],
                origin=p["opportunity_id"],
            )
            if (
                same
                and p["status"] in ("rejected", "revoked")
                and anchor(r) in p["anchors"]
            ):
                audit["suppressed"].append(ref)
            if p["status"] == "pending":
                if (
                    same
                    and p.get("cutoff") == s.get("as_of")
                    and anchor(r) in p["anchors"]
                ):
                    audit["previous"].append(meta)
                continue
            if (
                not active(p, to)
                or dt(p["created"]) > to
                or not active(p, dt(r["occurred_at"]))
            ):
                if same:
                    audit["invalid"].append(meta)
                continue
            if r.get("author_contact_id") and r["author_contact_id"] != p["contact_id"]:
                holds.append(f"{ref} 历史账号与本次联系人不一致，暂停确认。")
                continue
            applicable.append((same, p, meta))
        if not applicable:
            continue
        if len({p["contact_id"] for _, p, _ in applicable}) != 1:
            holds.append(f"{ref} 账号指向多个联系人，需先核实。")
            continue
        exact = [(p, m) for same, p, m in applicable if same]
        p = applicable[0][1]
        if not exact:
            if r["role"] != "unknown":
                continue
            for _, other, meta in applicable:
                audit["hints"].append({**meta, "contact_id": other["contact_id"]})
            # 跨项目的历史权限不能作为本项目的事实；仅在本项目另有同人证据时建议复核。
            continue
        p, meta = exact[0]
        if len({x["role"] for x, _ in exact}) > 1 or r["role"] not in (
            "unknown",
            p["role"],
        ):
            holds.append(f"{ref} 本轮与档案角色不同，请复核有效期。")
            continue
        if any(m["ref"] == ref and m["status"] == "conflict" for m in mapping):
            continue
        old = next(
            (m["status"] for m in mapping if m["ref"] == ref),
            "manual_role" if r["role"] != "unknown" else "unknown",
        )
        counts[old] = counts.get(old, 1) - 1
        counts["profile"] = counts.get("profile", 0) + 1
        r.update(
            role=p["role"],
            author_contact_id=p["contact_id"],
            speaker=ctx["primary_contact"]["name"]
            if p["contact_id"] == ctx["primary_contact"]["id"]
            else "商机联系人-" + p["contact_id"][:8],
        )
        mapping = [m for m in mapping if m["ref"] != ref]
        mapping.append(
            dict(
                ref=ref,
                status="profile",
                contact_id=p["contact_id"],
                role=p["role"],
                basis=[p["reason"]],
            )
        )
        audit["hits"].append(meta)
    return dict(
        context={**ctx, "evidence": rows},
        memory={
            **memory,
            "holds": holds,
            "mapping": mapping,
            "identity": {k: v for k, v in counts.items() if v},
            "profiles": audit,
        },
    )


def proposed(inputs, s, p, jid):
    """需要稳定商机和可追溯的主体。同名、匿名单句不能建档。"""
    op, cust = scope(inputs)
    rows = [s["context"]["evidence"][int(ref[1:]) - 1] for ref in p["refs"]]
    keys = sorted({k for r in rows for k in aliases(r)})
    cid = p.get("contact_id")
    if not op or not (keys or cid):
        return None
    return dict(
        profile_id=digest(op, cust, keys or [cid]),
        customer_id=cust,
        opportunity_id=op,
        title=inputs["opportunity"]["name"],
        customer=inputs["opportunity"]["customer_name"],
        contact_id=cid,
        keys=keys,
        revision=1,
        created=now(),
        status="pending",
        role=p["role"],
        reason="模型与行为规则建议，尚未人工核实",
        source_job=jid,
        cutoff=inputs.get("as_of"),
        functions=sorted({a["function"] for a in p["actions"]}),
        evidence=[dict(id=r["id"], version=r["version"]) for r in rows],
        anchors=sorted(anchor(r) for r in rows),
        valid_from=min(rows, key=lambda r: dt(r["occurred_at"]))["occurred_at"],
        valid_to=None,
    )


def observe(db, tenant, jid, data):
    """和等待状态同事务写入首次建议；重复回放不会不断新增相同版本。"""
    if not any(x["node"] == "confirm" for x in data.get("pending", [])):
        return
    state = data["state"]
    if not scope(data["inputs"])[0] or state["audit"]["holds"]:
        return
    current = {p["profile_id"]: p for p in heads(db, tenant, *scope(data["inputs"]))}
    for proposal in state["verification"]["roles"]:
        rec = proposed(data["inputs"], state, proposal, jid)
        if not rec:
            continue
        pid = rec["profile_id"]
        old = current.get(pid)
        if old and (old["status"] != "pending" or old["anchors"] == rec["anchors"]):
            continue
        if old:
            prior = next(
                (x for x in data["supplement"]["profiles"] if x["profile_id"] == pid),
                None,
            )
            if (
                not prior
                or prior["revision"] != old["revision"]
                or (
                    old.get("cutoff")
                    and rec.get("cutoff")
                    and dt(old["cutoff"]) > dt(rec["cutoff"])
                )
            ):
                continue
            rec["revision"] = old["revision"] + 1
        append(db, tenant, rec)
        current[pid] = rec


def conflicts(existing, record):
    for p in existing:
        if p["profile_id"] == record["profile_id"] or p["status"] != "confirmed":
            continue
        if p["opportunity_id"] != record["opportunity_id"]:
            continue
        if p.get("valid_to") and dt(p["valid_to"]) <= dt(record["valid_from"]):
            continue
        if record.get("valid_to") and dt(record["valid_to"]) <= dt(p["valid_from"]):
            continue
        if p["contact_id"] == record["contact_id"] or set(p["keys"]) & set(
            record["keys"]
        ):
            raise HTTPException(
                409, "本商机已有同一联系人或账号档案，请在角色档案中核对后变更。"
            )


def before_resume(db, tenant, jid, data, item, answer):
    """在提交人工决定的同一事务中记账，检查在途草稿是否引用过期版本。"""
    op, cust = scope(data["inputs"])
    if not op:
        return
    state = data["state"]
    current = heads(db, tenant, op, cust)
    by_id = {p["profile_id"]: p for p in current}
    moment = datetime.now(timezone.utc)
    if answer.get("action") in ("保留草稿", "资料已变更，停止本轮"):
        return
    usage = state["memory"].get("profiles", {})
    for hit in usage.get("hits", []) + usage.get("hints", []):
        actual = by_id.get(hit["profile_id"])
        if (
            not actual
            or actual["revision"] != hit["revision"]
            or not active(actual, moment)
        ):
            raise HTTPException(409, "引用的角色已变化或到期，请重新分析。")
    for entry in data.get("role_writes", []):
        actual = by_id.get(entry["profile_id"])
        if (
            not actual
            or actual["revision"] != entry["revision"]
            or (actual["status"] == "confirmed" and not active(actual, moment))
        ):
            raise HTTPException(409, "本轮核实后档案已变化，请重新分析。")
    if item["node"] == "confirm" and answer.get("action") == "确认当前快照":
        seen = {p["profile_id"]: p["revision"] for p in data["supplement"]["profiles"]}
        seen.update(
            {p["profile_id"]: p["revision"] for p in data.get("role_writes", [])}
        )
        for p in current:
            if (
                p["opportunity_id"] == op
                and p["customer_id"] == cust
                and active(p, moment)
                and seen.get(p["profile_id"]) != p["revision"]
                and any(match(p, r) for r in state["context"]["evidence"])
            ):
                raise HTTPException(409, "本单联系人角色有新版本，请重新分析后确认。")
    if item["node"] != "role_review" or answer["outcome"] == "返回草稿":
        return
    p = next(r for r in state["verification"]["roles"] if r["key"] == answer["key"])
    rec = proposed(data["inputs"], state, p, jid)
    if not rec:
        if answer["outcome"] == "驳回建议":
            return
        rec = proposed(
            data["inputs"], state, {**p, "contact_id": answer["contact"]}, jid
        )
        if not rec:
            return
        if rec["profile_id"] in by_id:
            raise HTTPException(409, "已有同一联系人档案，请在档案页核对。")
        rec["revision"] = 0
        by_id[rec["profile_id"]] = rec
    old = by_id.get(rec["profile_id"])
    prior = next(
        (
            x
            for x in data["supplement"]["profiles"]
            if x["profile_id"] == rec["profile_id"]
        ),
        None,
    )
    if (
        not old
        or (not prior and old["source_job"] != jid)
        or (prior and prior["revision"] != old["revision"] and old["source_job"] != jid)
        or old["status"] != "pending"
    ):
        raise HTTPException(409, "角色档案已变化或已处理，请在角色档案中复核。")
    if answer["outcome"] == "驳回建议":
        rec.update(status="rejected")
    else:
        rec.update(
            status="confirmed",
            contact_id=answer["contact"],
            role="power_supporter"
            if answer["outcome"] == "确认权力支持者"
            else "supporter",
        )
        conflicts(current, rec)
    rec.update(revision=old["revision"] + 1, reason=answer["reason"].strip())
    append(db, tenant, rec)
    data.setdefault("role_writes", []).append(
        dict(profile_id=rec["profile_id"], revision=rec["revision"])
    )


class Change(DTO):
    expected_revision: int = Field(ge=0, strict=True)
    action: Literal["confirm", "change", "revoke", "reject"]
    role: Literal["supporter", "power_supporter"] | None = None
    contact_id: Id | None = None
    reason: str = Field(min_length=2, max_length=300)
    valid_from: AwareDatetime | None = None
    valid_to: AwareDatetime | None = None


class Create(Change):
    opportunity_id: Id
    customer_id: Id
    contact_id: Id
    title: Text
    customer: Text
    identity_key: str | None = Field(None, min_length=1, max_length=150)


def public(p):
    return {
        **{k: v for k, v in p.items() if k not in ("keys", "anchors")},
        "expired": p["status"] == "confirmed"
        and not active(p, datetime.now(timezone.utc)),
    }


def install(app, tenant):
    def repo():
        return app.state.agent.repository

    @app.get("/api/pp-roles")
    def listing():
        with repo().connect() as db:
            return [public(p) for p in heads(db, tenant)]

    @app.get("/api/pp-roles/{pid}")
    def history(pid: str):
        with repo().connect() as db:
            rows = db.execute(
                "SELECT body FROM pp_role_event WHERE tenant_id=? AND profile_id=? ORDER BY revision DESC",
                (tenant, pid),
            )
            return [public(json.loads(x["body"])) for x in rows]

    def write(change, pid):
        with repo().connect() as db:
            db.lock_writes()
            all_rows = heads(db, tenant)
            old = next((p for p in all_rows if p["profile_id"] == pid), None)
            if change.expected_revision != (old["revision"] if old else 0):
                raise HTTPException(409, "档案版本已变化，请刷新后重试。")
            if isinstance(change, Create):
                if (
                    old
                    or change.action != "confirm"
                    or not all(
                        UUID(x).int
                        for x in [
                            change.customer_id,
                            change.contact_id,
                            change.opportunity_id,
                        ]
                    )
                ):
                    raise HTTPException(
                        422, "请提供有效客户、商机及联系人标识，已有记录请使用变更。"
                    )
                rec = dict(
                    opportunity_id=change.opportunity_id,
                    customer_id=change.customer_id,
                    title=change.title,
                    customer=change.customer,
                    contact_id=change.contact_id,
                    keys=aliases(change.model_dump()),
                    source_job=None,
                    evidence=[],
                    functions=[],
                    anchors=[],
                    cutoff=None,
                )
            else:
                if not old:
                    raise HTTPException(404, "未找到角色档案")
                rec = dict(old)
                allowed = {
                    "pending": {"confirm", "reject"},
                    "confirmed": {"change", "revoke"},
                    "rejected": {"confirm"},
                    "revoked": {"confirm"},
                }
                if change.action not in allowed[old["status"]]:
                    raise HTTPException(409, "当前状态不允许该操作")
            stamp = now()
            rec.update(
                profile_id=pid,
                revision=change.expected_revision + 1,
                created=stamp,
                reason=change.reason,
                action=change.action,
            )
            if change.action in ("revoke", "reject"):
                rec.update(
                    status="revoked" if change.action == "revoke" else "rejected",
                    valid_to=stamp,
                )
            else:
                if (
                    not change.role
                    or not change.contact_id
                    or not UUID(change.contact_id).int
                    or (rec["contact_id"] and rec["contact_id"] != change.contact_id)
                ):
                    raise HTTPException(422, "请核实角色和联系人。已有联系人不可替换。")
                start = change.valid_from or dt(stamp)
                if start > dt(stamp) or (
                    change.valid_to and change.valid_to <= dt(stamp)
                ):
                    raise HTTPException(
                        422, "生效时间不能晚于现在，到期时间必须晚于现在。"
                    )
                rec.update(
                    status="confirmed",
                    contact_id=change.contact_id,
                    role=change.role,
                    valid_from=start.isoformat(),
                    valid_to=change.valid_to.isoformat() if change.valid_to else None,
                )
                conflicts(all_rows, rec)
            append(db, tenant, rec)
            return public(rec)

    @app.post("/api/pp-roles")
    def create(change: Create):
        pid = digest(
            change.opportunity_id,
            change.customer_id,
            aliases(change.model_dump()) or [change.contact_id],
        )
        return write(change, pid)

    @app.post("/api/pp-roles/{pid}")
    def update(pid: str, change: Change):
        return write(change, pid)
