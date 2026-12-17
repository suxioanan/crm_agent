"""P1 本地只读历史档案和按商机生效的身份映射。档案在入队时冻结。"""

import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values
from pydantic import Field

from lead_agent.agents.ppvvcc.schemas import (
    DTO,
    Binding,
    Fact,
    Id,
    Text,
    check_scope,
    facts,
)


class Archive(DTO):
    opportunity_id: Id
    customer_name: Text
    bindings: list[Binding] = Field(default_factory=list, max_length=500)
    records: list[Fact] = Field(default_factory=list, max_length=2000)


def dt(value):
    return datetime.fromisoformat(value)


def prepare(tenant, inputs):
    """只接受服务端配置根目录和规范化 UUID。过滤截止时间以后及其他商机的数据。"""
    if not inputs.get("load_archive"):
        return {}
    root = os.environ.get("PPVVCC_HISTORY_DIR") or dotenv_values(
        ".env.local", interpolate=False
    ).get("PPVVCC_HISTORY_DIR")
    if not root or not re.fullmatch(r"[\w-]+", tenant):
        raise ValueError("未配置本地目录")
    op = inputs["opportunity"]
    folder = Path(root).resolve() / tenant
    path = folder / (op["id"] + ".json")
    if path.resolve() != path or path.stat().st_size > 4_194_304:
        raise ValueError("档案路径或大小异常")
    doc = Archive.model_validate_json(path.read_bytes())
    if doc.opportunity_id != op["id"] or doc.customer_name != op["customer_name"]:
        raise ValueError("商机或客户不一致")
    cutoff = dt(inputs["as_of"])
    records = []
    skipped = 0
    for f in doc.records:
        if f.opportunity_id != op["id"] or not (f.locator or f.id):
            raise ValueError("缺少活动归属或来源定位")
        if dt(f.occurred_at) > cutoff:
            skipped += 1
            continue
        check_scope(f, op)
        records.append(f.model_dump(mode="json", exclude_none=True))
    bindings = [
        b.model_dump(mode="json") for b in doc.bindings if b.valid_from <= cutoff
    ]
    return dict(archive=dict(records=records, bindings=bindings, skipped=skipped))


def merge(s):
    """优先保留已选版本，不自动替换。不同版本或原文冲突需要人工重选。"""
    ctx = s["context"]
    archive = s.get("archive", {})
    rows = list(ctx["evidence"])
    holds = []
    duplicate = 0
    by_id = {r["id"]: r for r in rows}

    def key(r):
        return (r["source"], r["locator"]) if r.get("locator") else None

    by_key = {key(r): r for r in rows if key(r)}
    pending = (
        facts(archive.get("records", []), ctx["opportunity"]["id"])
        if archive.get("records")
        else []
    )
    extra = []
    for r in pending:
        old = by_id.get(r["id"]) or by_key.get(key(r))
        if old:
            if any(
                old.get(f) != r.get(f)
                for f in (
                    "version",
                    "revision",
                    "quote",
                    "occurred_at",
                    "identity_key",
                    "role",
                )
            ):
                holds.append("历史档案与所选活动存在版本或内容冲突，须核实后重新分析。")
            duplicate += 1
            continue
        by_id[r["id"]] = r
        if key(r):
            by_key[key(r)] = r
        extra.append(r)
    # 只截历史，不挤掉本轮显式选择。较长录音/材料按字符预算分配。
    used = sum(len(r["quote"]) for r in rows)
    accepted = []
    for r in extra:
        if len(accepted) >= 100 or used + len(r["quote"]) > 48000:
            continue
        accepted.append(r)
        used += len(r["quote"])
    rows = sorted(rows + accepted, key=lambda r: dt(r["occurred_at"]), reverse=True)
    return dict(
        context={**ctx, "evidence": rows},
        versions={r["id"]: r["version"] for r in rows},
        memory=dict(
            added=len(accepted),
            duplicates=duplicate,
            after_cutoff=archive.get("skipped", 0),
            truncated=len(extra) - len(accepted),
            holds=sorted(set(holds)),
            media=dict(Counter(x["medium"] for x in rows)),
        ),
    )


def resolve(s):
    """只在同一商机内用渠道账号范围的发言人键匹配，不以姓名、称呼、群名推断支持级别。"""
    links = [*s.get("bindings", []), *s.get("archive", {}).get("bindings", [])]
    ctx = s["context"]
    rows = []
    counts = Counter()
    holds = list(s["memory"]["holds"])
    mapping = []
    for i, original in enumerate(ctx["evidence"], 1):
        r = original.copy()
        rows.append(r)
        if r["medium"] in ("voice", "call", "image", "reply") or r["source"] == "phone":
            r["written"] = False
        if r["role"] == "sales":
            counts["sales"] += 1
            continue
        if r["medium"] in ("call", "image"):
            r.update(role="unknown")
            r.pop("author_contact_id", None)
            counts["unattributed"] += 1
            continue
        key = r.get("identity_key")
        at = dt(r["occurred_at"])
        candidates = [b for b in links if b["identity_key"] == key]
        active = [
            b
            for b in candidates
            if dt(b["valid_from"]) <= at
            and (not b.get("valid_to") or at < dt(b["valid_to"]))
        ]
        verified = [b for b in active if b["method"] != "candidate"]
        ids = {b["contact_id"] for b in verified}
        if r.get("author_contact_id"):
            ids.add(r["author_contact_id"])
        roles = {b["role"] for b in verified if b["role"] != "unknown"}
        if r["role"] != "unknown":
            roles.add(r["role"])
        if len(ids) > 1 or len(roles) > 1:
            status = "conflict"
            holds.append(f"E{i} 发言人或角色冲突，请核实绑定。")
            r.update(role="unknown")
            r.pop("author_contact_id", None)
        elif ids:
            cid = next(iter(ids))
            r["author_contact_id"] = cid
            r["role"] = next(iter(roles), "unknown")
            status = (
                "confirmed"
                if any(b["method"] == "confirmed" for b in verified)
                else ("exact" if verified else "manual")
            )
            r["speaker"] = (
                ctx["primary_contact"]["name"]
                if cid == ctx["primary_contact"]["id"]
                else "商机联系人-" + cid[:8]
            )
        elif r["role"] != "unknown":
            status = "manual_role"
        else:
            status = "candidate" if active else ("outside" if candidates else "unknown")
        counts[status] += 1
        if status not in ("unknown", "manual_role"):
            mapping.append(
                dict(
                    ref=f"E{i}",
                    status=status,
                    role=r["role"],
                    contact_id=r.get("author_contact_id"),
                    basis=list(
                        dict.fromkeys(
                            b["role_basis"] for b in verified if b.get("role_basis")
                        )
                    ),
                )
            )
    return dict(
        context={**ctx, "evidence": rows},
        memory={
            **s["memory"],
            "holds": holds,
            "mapping": mapping,
            "identity": dict(counts),
        },
    )
