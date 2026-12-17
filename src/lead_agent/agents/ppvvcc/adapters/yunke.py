"""接收已完成商机归属和媒体解析的本机云客事件，合并未确认批次并自动入队。"""

import json
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field

from lead_agent.agents.ppvvcc.nodes.cycles import latest
from lead_agent.agents.ppvvcc.nodes.memory import dt
from lead_agent.agents.ppvvcc.schemas import DTO, Fact, Id


class Batch(DTO):
    opportunity_id: Id
    messages: list[Fact] = Field(min_length=1, max_length=50)


def head(db, tenant, op):
    row = db.execute(
        "SELECT revision,body,job_id FROM pp_yunke_head WHERE tenant_id=? AND opportunity_id=?",
        (tenant, op),
    ).first()
    return (
        (row["revision"], json.loads(row["body"]), row["job_id"])
        if row
        else (0, {}, None)
    )


def merge(previous, pending, messages, op):
    """按来源、记录号和版本幂等。退版或同版本内容冲突时整批拒绝。"""
    rows = {
        (r["source"], r["locator"]): r
        for r in previous["source_rows"]
        if r.get("locator")
    }
    additions = 0
    for msg in messages:
        if (
            msg.source not in ("wechat", "wecom", "phone")
            or msg.opportunity_id != op
            or not msg.locator
            or msg.role not in ("sales", "unknown")
            or msg.author_contact_id
        ):
            raise HTTPException(
                422, "只接收属于本商机、带来源定位的云客活动。客户角色由本地档案核实。"
            )
        key = msg.source + "/" + msg.locator
        old = pending.get(key) or rows.get((msg.source, msg.locator))
        item = msg.model_dump(mode="json", exclude_none=True)
        if old:
            if msg.version < old["version"] or (
                msg.id and old.get("id") and msg.id != old["id"]
            ):
                raise HTTPException(409, "活动版本回退或编号冲突")
            if msg.version == old["version"]:
                if dt(old["occurred_at"]) != dt(msg.occurred_at) or any(
                    item.get(k) != old.get(k)
                    for k in (
                        "quote",
                        "role",
                        "identity_key",
                        "medium",
                        "written",
                        "speaker",
                        "statement_kind",
                    )
                ):
                    raise HTTPException(409, "同版本云客消息内容不同，请先核实版本")
                continue
        if msg.id and any(
            r.get("id") == msg.id
            and (r["locator"], r["source"]) != (msg.locator, msg.source)
            for r in [*rows.values(), *pending.values()]
        ):
            raise HTTPException(409, "同一活动编号不能绑定不同云客消息")
        pending[key] = item
        additions += 1
    if len(pending) > 50:
        raise HTTPException(409, "未确认消息超过 50 条，请先处理当前批次后重试")
    return additions


def install(app, tenant, enqueue, get):
    from lead_agent.agent_debug import Start, check_size, now

    @app.post("/api/pp-yunke/messages", status_code=202)
    def receive(batch: Batch, expected_tenant: str | None = None):
        """沿用工作台本机访问限制，入队与记录接收进度在同一事务中完成。"""
        if expected_tenant is not None and expected_tenant != tenant:
            raise HTTPException(409, "租户不一致")
        check_size(batch.model_dump(mode="json"))
        op = batch.opportunity_id
        with app.state.agent.repository.connect() as db:
            db.lock_writes()
            row = latest(db, tenant, op)
            if not row:
                raise HTTPException(409, "本商机尚未确认分析基线，请完成首轮后重试")
            previous = json.loads(row["body"])
            revision, pending, job = head(db, tenant, op)
            count = merge(previous, pending, batch.messages, op)
            if not count:
                status = (
                    db.execute(
                        "SELECT status FROM studio_job WHERE id=? AND tenant_id=?",
                        (job, tenant),
                    ).first()
                    if job
                    else None
                )
                if not pending or (
                    status
                    and status["status"] not in ("FAILED", "CANCELLED", "COMPLETED")
                ):
                    return dict(
                        id=job if pending else previous["job"],
                        duplicate=True,
                        accepted=0,
                    )
            inputs = dict(
                opportunity=previous["context"]["opportunity"],
                primary_contact=previous["context"]["primary_contact"],
                evidence_mode="incremental",
                as_of=now(),
                bindings=previous.get("bindings", []),
                load_archive=previous.get("load_archive", False),
                evidence=list(pending.values()),
            )
            if revision:
                db.execute(
                    "UPDATE pp_yunke_head SET revision=?,body=? WHERE tenant_id=? AND opportunity_id=?",
                    (revision + 1, json.dumps(pending, ensure_ascii=False), tenant, op),
                )
            else:
                db.execute(
                    "INSERT INTO pp_yunke_head(tenant_id,opportunity_id,revision,job_id,body) VALUES(?,?,?,?,?)",
                    (tenant, op, 1, "", json.dumps(pending, ensure_ascii=False)),
                )
            result = enqueue(
                db,
                "ppvvcc",
                Start(
                    request_id=uuid4(), revision=get("ppvvcc").revision, inputs=inputs
                ),
                trigger="yunke",
            )
            db.execute(
                "UPDATE pp_yunke_head SET job_id=? WHERE tenant_id=? AND opportunity_id=?",
                (result["id"], tenant, op),
            )
            return dict(**result, duplicate=False, accepted=count, pending=len(pending))


class Inbox:
    """可选本地投递目录。只扫描本租户的完整批次，API 接单成功后才写回执。"""

    def __init__(self, settings):
        import re
        from pathlib import Path

        self.folder = None
        self.next_scan = 0
        if settings.yunke_inbox:
            self.tenant = settings.workbench_tenant
            if not re.fullmatch(r"[\w-]+", self.tenant):
                raise ValueError("云客投递目录需要规范的租户名")
            self.folder = Path(settings.yunke_inbox).resolve() / self.tenant
            self.url = f"http://127.0.0.1:{settings.port}/api/pp-yunke/messages"

    def poll(self, logger):
        import hashlib
        import time

        import httpx

        if not self.folder or time.monotonic() < self.next_scan:
            return
        self.next_scan = time.monotonic() + 10
        try:
            if self.folder.resolve() != self.folder or not self.folder.is_dir():
                logger.warning("云客投递目录不存在或不是本租户目录")
                return
            batches = sorted(self.folder.glob("*.yunke.json"))
        except OSError:
            logger.warning("云客投递目录不可读")
            return
        for path in batches:
            try:
                if path.resolve() != path or path.stat().st_size > 131072:
                    logger.warning("忽略超长或链接形式的云客批次")
                    continue
                raw = path.read_bytes()
                fingerprint = hashlib.sha256(raw).hexdigest()
                ack = path.with_suffix(".ack")
                if ack.resolve() != ack:
                    continue
                if ack.exists() and ack.read_text(encoding="utf8").startswith(
                    fingerprint + " "
                ):
                    continue
                response = httpx.post(
                    self.url,
                    params={"expected_tenant": self.tenant},
                    content=raw,
                    headers={
                        "Content-Type": "application/json",
                        "X-Workbench": "local",
                    },
                    trust_env=False,
                    timeout=5,
                )
                response.raise_for_status()
                jid = response.json()["id"]
                ack.write_text(fingerprint + " " + jid, encoding="utf8")
                logger.info("云客批次已接收，调试任务 %s", jid)
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
                logger.warning(
                    "云客批次 %s 未接收，下轮重试（%s）", path.name, type(exc).__name__
                )
