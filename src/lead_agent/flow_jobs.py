"""本机工作流资源与运行接口。审批决定进入队列，由同一个 Worker 恢复检查点。"""

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from langgraph.types import Command
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError

from lead_agent.agent_registry import PREFIX as AGENT_PREFIX
from lead_agent.agents.ppvvcc_v1.graph import FLOW as PP_FLOW
from lead_agent.flow_engine import (
    Definition,
    agent_options,
    catalog,
    compile_flow,
    inputs,
    restore_definition,
    structure,
    validate,
)
from lead_agent.flow_extensions import Budget, prepare
from lead_agent.studio_assets import install_assets, lookup, resources


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class Change(BaseModel):
    flow: Definition
    revision: str = ""


class Launch(BaseModel):
    flow: Definition | None = None
    version: int = Field(ge=0, default=0)
    inputs: dict[str, str]
    external: bool = Field(default=False, strict=True)
    suite: str = ""
    request_id: UUID | None = None


class Decision(BaseModel):
    node: str
    approved: bool = Field(strict=True)
    comment: str = Field(default="", max_length=1000)


def versions(db, tenant, key):
    if not key.startswith("wf_"):
        raise HTTPException(404, "找不到流程")
    rows = db.execute(
        """SELECT version,revision,definition,created_at FROM workflow_version
    WHERE tenant_id=? AND agent_code=? ORDER BY version DESC""",
        (tenant, key),
    ).fetchall()
    if not rows:
        raise HTTPException(404, "找不到流程")
    return [
        dict(
            version=r["version"],
            revision=r["revision"],
            flow=restore_definition(json.loads(r["definition"])),
            created=r["created_at"],
        )
        for r in rows
    ]


def detail(db, tenant, key):
    rows = versions(db, tenant, key)
    return dict(id=key, draft=rows[-1], history=rows[:-1])


def save_job(db, jid, status, payload):
    db.execute(
        "UPDATE studio_job SET status=?,updated=?,payload=? WHERE id=?",
        (status, now(), dump(payload), jid),
    )


def decode_payload(raw):
    """坏快照保留原始数据供排查，禁止将其作为可执行定义恢复。"""
    payload = json.loads(raw)
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("trace"), list)
        or not isinstance(payload.get("inputs"), dict)
        or not isinstance(payload.get("external"), bool)
    ):
        raise ValueError("无效的任务快照")
    dump(payload).encode("utf8")
    Definition.model_validate(restore_definition(payload["flow"]))
    return payload


CORRUPT = (ValueError, TypeError, KeyError, AttributeError, RecursionError)


def job(db, tenant, jid):
    row = db.execute(
        "SELECT * FROM studio_job WHERE tenant_id=? AND id=?", (tenant, jid)
    ).first()
    if not row or row["flow_id"] == PP_FLOW or row["flow_id"].startswith(AGENT_PREFIX):
        raise HTTPException(404, "运行不存在")
    data = dict(row)
    try:
        payload = decode_payload(data.pop("payload"))
    except CORRUPT as exc:
        raise HTTPException(409, "运行快照损坏或版本不兼容，请检查原始记录") from exc
    # 0005 及以前的轨迹作为前缀，升级后仅追加新步骤。
    payload["trace"].extend(
        json.loads(step["detail"])
        for step in db.execute(
            "SELECT detail FROM studio_step WHERE job_id=? ORDER BY seq", (jid,)
        )
    )
    # 执行快照保留在服务端，查看运行记录无需返回完整知识库和子流程。
    payload.pop("assets", None)
    payload.pop("children", None)
    data = {**payload, **data}
    return data


def install(app, tenant):
    install_assets(app, tenant)

    def repo():
        return app.state.agent.repository

    @app.get("/api/flows")
    def library():
        with repo().connect() as db:
            rows = db.execute(
                """SELECT agent_code,definition,created_at FROM workflow_version
                WHERE tenant_id=? AND version=0 ORDER BY created_at DESC""",
                (tenant,),
            ).fetchall()
            latest = {
                r["agent_code"]: r["v"]
                for r in db.execute(
                    "SELECT agent_code,MAX(version) AS v FROM workflow_version WHERE tenant_id=? GROUP BY agent_code",
                    (tenant,),
                )
            }
            assets = resources(db, tenant, metadata_only=True)
            choices = []
            for version in db.execute(
                "SELECT agent_code,version,definition FROM workflow_version WHERE tenant_id=? AND version>0 ORDER BY created_at DESC",
                (tenant,),
            ):
                if version["agent_code"].startswith("wf_"):
                    definition = json.loads(version["definition"])
                    root = next(n for n in definition["nodes"] if n["kind"] == "START")
                    choices.append(
                        dict(
                            ref=version["agent_code"] + "@" + str(version["version"]),
                            title=definition["title"],
                            version=version["version"],
                            inputs=root["config"]["inputs"],
                        )
                    )
            flows = []
            agents = agent_options(db)
            for code, option in agents.items():
                option["version"] = max(1, latest.get(code, 1))
            for r in rows:
                key = r["agent_code"]
                if key.startswith("wf_"):
                    f = json.loads(r["definition"])
                    flows.append(
                        dict(
                            id=key,
                            title=f["title"],
                            count=len(f["nodes"]),
                            version=latest[key],
                            updated=r["created_at"],
                        )
                    )
        return dict(
            flows=flows,
            assets=assets,
            choices=choices,
            registry=catalog(),
            agents=agents,
            model=bool(app.state.agent.model_provider),
        )

    @app.get("/api/flows/{key}")
    def read(key: str):
        with repo().connect() as db:
            return detail(db, tenant, key)

    @app.post("/api/flows/{key}/{action}")
    def edit(key: str, action: Literal["draft", "validate", "publish"], body: Change):
        try:
            if action == "draft":
                structure(body.flow)
            else:
                with repo().connect() as db:
                    prepare(db, tenant, key, body.flow)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if action == "validate":
            return {"valid": True}
        with repo().connect() as db:
            db.lock_writes()
            if key == "new":
                key = "wf_" + uuid4().hex
                version = 1
            else:
                data = detail(db, tenant, key)
                if body.revision != data["draft"]["revision"]:
                    raise HTTPException(409, "草稿已在其他窗口修改，请返回列表重新打开")
                version = len(data["history"]) + 1
                db.execute(
                    "DELETE FROM workflow_version WHERE tenant_id=? AND agent_code=? AND version=0",
                    (tenant, key),
                )
            for number in [0, version] if action == "publish" else [0]:
                db.execute(
                    """INSERT INTO workflow_version(tenant_id,agent_code,version,revision,definition,created_at)
                   VALUES(?,?,?,?,?,?)""",
                    (
                        tenant,
                        key,
                        number,
                        uuid4().hex,
                        body.flow.model_dump_json(),
                        now(),
                    ),
                )
            return detail(db, tenant, key)

    @app.post("/api/flow-runs/{key}", status_code=202)
    def launch(key: str, body: Launch):
        # 一次提交对应一组作业，请求丢失后重发同一表单只能取回原批次。
        token = body.request_id or uuid4()
        anchor = (
            "run_"
            + hashlib.sha256(dump([tenant, key, str(token)]).encode()).hexdigest()[:32]
        )
        fingerprint = hashlib.sha256(
            json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()
        ).hexdigest()
        with repo().connect() as db:
            db.lock_writes()
            previous = db.execute(
                "SELECT id FROM studio_job WHERE id=? AND tenant_id=?", (anchor, tenant)
            ).first()
            if previous:
                stored = job(db, tenant, anchor)
                if stored.get("fingerprint") != fingerprint:
                    raise HTTPException(
                        409, "同一请求已提交其他内容，请重新打开运行窗口"
                    )
                return stored
            data = detail(db, tenant, key)
            flow = body.flow
            if body.version:
                if (
                    flow is not None
                    or not data["history"]
                    or body.version != data["history"][0]["version"]
                ):
                    raise HTTPException(409, "请重新加载最新发布版本")
                flow = Definition.model_validate(data["history"][0]["flow"])
            if not flow:
                raise HTTPException(422, "缺少草稿")
            try:
                root, _ = validate(flow)
                dependencies = prepare(
                    db,
                    tenant,
                    key,
                    flow,
                    body.external,
                    bool(app.state.agent.model_provider),
                )
                cases = [dict(inputs=body.inputs)]
                if body.suite:
                    if not body.version or any(
                        n.kind == "APPROVAL" for n in flow.nodes
                    ):
                        raise ValueError("批量评测请选择无人工审批的已发布流程")
                    suite = lookup(db, tenant, body.suite, "suite")
                    cases = json.loads(suite["body"]["cases"])
                for case in cases:
                    if set(case["inputs"]) != set(inputs(root)) or any(
                        not v.strip() for v in case["inputs"].values()
                    ):
                        raise ValueError("输入与开始节点的必填变量不一致")
                    if len(dump(case["inputs"]).encode()) > 32768:
                        raise ValueError("单条输入超过 32 KB")
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            batch = uuid4().hex
            for i, case in enumerate(cases):
                jid = anchor if i == len(cases) - 1 else "run_" + uuid4().hex
                payload = dict(
                    fingerprint=fingerprint,
                    flow=flow.model_dump(),
                    **dependencies,
                    inputs=case["inputs"],
                    external=body.external,
                    trace=[],
                    decisions=[],
                )
                if body.suite:
                    payload["evaluation"] = dict(
                        batch=batch,
                        total=len(cases),
                        suite=body.suite,
                        index=i + 1,
                        expected=case["expected"],
                        match=case.get("match", "contains"),
                    )
                db.execute(
                    """INSERT INTO studio_job(id,tenant_id,flow_id,version,title,status,created,updated,payload)
                VALUES(?,?,?,?,?,'QUEUED',?,?,?)""",
                    (
                        jid,
                        tenant,
                        key,
                        body.version,
                        flow.title,
                        now(),
                        now(),
                        dump(payload),
                    ),
                )
                if body.suite:
                    db.execute(
                        "INSERT INTO studio_evaluation(job_id,tenant_id,created,detail) VALUES(?,?,?,?)",
                        (
                            jid,
                            tenant,
                            now(),
                            dump(
                                dict(
                                    **payload["evaluation"],
                                    external=body.external,
                                    actual="",
                                )
                            ),
                        ),
                    )
            return job(db, tenant, jid)

    @app.get("/api/evaluations")
    def evaluations():
        with repo().connect() as db:
            reports = []
            for r in db.execute(
                """SELECT j.id,j.title,j.version,j.created,j.status,e.detail
                  FROM studio_evaluation e JOIN studio_job j ON j.id=e.job_id AND j.tenant_id=e.tenant_id
                  WHERE e.tenant_id=? ORDER BY e.created DESC,e.job_id DESC LIMIT 500""",
                (tenant,),
            ):
                reports.append(
                    {
                        **json.loads(r["detail"]),
                        **{
                            k: r[k]
                            for k in ("id", "title", "version", "created", "status")
                        },
                    }
                )
            return reports

    @app.get("/api/flow-jobs")
    def history():
        with repo().connect() as db:
            # 活跃任务不能因新的批量评测而被最近运行的截断窗口挤掉。
            base = "SELECT id,flow_id,title,status,version,created FROM studio_job WHERE tenant_id=? AND flow_id<>? AND flow_id NOT LIKE ? "
            active = db.execute(
                base
                + "AND status IN ('QUEUED','RUNNING','WAITING') ORDER BY created DESC",
                (tenant, PP_FLOW, AGENT_PREFIX + "%"),
            ).fetchall()
            ended = db.execute(
                base
                + "AND status NOT IN ('QUEUED','RUNNING','WAITING') ORDER BY created DESC LIMIT 100",
                (tenant, PP_FLOW, AGENT_PREFIX + "%"),
            ).fetchall()
            return [dict(r) for r in [*active, *ended]]

    @app.get("/api/flow-jobs/{jid}")
    def result(jid: str):
        with repo().connect() as db:
            return job(db, tenant, jid)

    @app.post("/api/flow-jobs/{jid}/approve")
    def approve(jid: str, body: Decision):
        with repo().connect() as db:
            db.lock_writes()
            row = job(db, tenant, jid)
            if (
                row["status"] != "WAITING"
                or not isinstance(row.get("pending"), dict)
                or row["pending"].get("node") != body.node
            ):
                raise HTTPException(409, "此审批已处理或节点已变化")
            payload = json.loads(
                db.execute("SELECT payload FROM studio_job WHERE id=?", (jid,)).first()[
                    "payload"
                ]
            )
            payload.pop("pending")
            payload["resume"] = body.model_dump()
            payload["decisions"].append(
                dict(**body.model_dump(), at=now(), actor="local")
            )
            save_job(db, jid, "QUEUED", payload)
            return job(db, tenant, jid)


def db_calls(repo, jid):
    with repo.connect() as db:
        return db.execute(
            "SELECT count(*) AS cnt FROM studio_usage WHERE job_id=?", (jid,)
        ).first()["cnt"]


def recover_expired(repo):
    """先无锁读取过期候选，再按主键和时间条件回收，避免全表更新与抢占交叉持锁。"""
    expired = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
    with repo.connect() as db:
        ids = [
            r["id"]
            for r in db.execute(
                "SELECT id FROM studio_job WHERE status='RUNNING' AND updated<? ORDER BY updated LIMIT 32",
                (expired,),
            )
        ]
    for jid in ids:
        with repo.connect() as db:
            db.execute(
                "UPDATE studio_job SET status='EXPIRED' WHERE id=? AND status='RUNNING' AND updated<?",
                (jid, expired),
            )


def claim_one(repo):
    with repo.connect() as db:
        if db.backend == "sqlite":
            db.lock_writes()
        suffix = "" if db.backend == "sqlite" else " FOR UPDATE SKIP LOCKED"
        row = db.execute(
            "SELECT * FROM studio_job WHERE status='QUEUED' ORDER BY created,id LIMIT 1"
            + suffix
        ).first()
        if not row:
            return None
        jid = row["id"]
        db.execute(
            "UPDATE studio_job SET status='RUNNING',updated=? WHERE id=? AND status='QUEUED'",
            (now(), jid),
        )
        return row


def process_one(service):
    """仅在领取事务被数据库明确回滚时重试，执行和外部调用不在重试范围内。"""
    repo = service.repository
    if time.monotonic() >= getattr(service, "_studio_next_sweep", 0):
        recover_expired(repo)
        service._studio_next_sweep = time.monotonic() + 30
    for attempt in range(4):
        try:
            row = claim_one(repo)
            break
        except OperationalError as exc:
            if attempt == 3 or not (
                exc.orig.args[:1] == (1213,)
                or getattr(exc.orig, "sqlstate", None) in ("40001", "40P01")
            ):
                raise
            time.sleep(0.02 * (2**attempt))
    if not row:
        return False
    jid = row["id"]
    try:
        payload = (
            json.loads(row["payload"])
            if row["flow_id"] == PP_FLOW or row["flow_id"].startswith(AGENT_PREFIX)
            else decode_payload(row["payload"])
        )
        if not isinstance(payload, dict):
            raise ValueError("无效快照")
    except CORRUPT:
        with repo.connect() as db:
            db.execute(
                "UPDATE studio_job SET status='FAILED',updated=? WHERE id=? AND status='RUNNING'",
                (now(), jid),
            )
        logging.getLogger(__name__).error("studio_job %s invalid snapshot", jid)
        return True
    with repo.connect() as db:
        seq = db.execute(
            "SELECT COALESCE(MAX(seq),0) AS last_seq FROM studio_step WHERE job_id=?",
            (jid,),
        ).first()["last_seq"]

    # 长循环内部可能很久才返回父节点，独立更新租约，避免被另一 Worker 误判为失联。
    stop = Event()

    def renew():
        while not stop.wait(30):
            try:
                with repo.connect() as db:
                    changed = db.execute(
                        "UPDATE studio_job SET updated=? WHERE id=? AND status='RUNNING'",
                        (now(), jid),
                    )
                    if not changed.rowcount:
                        return
            except Exception:
                logging.getLogger(__name__).warning(
                    "studio_job %s heartbeat failed", jid
                )

    heartbeat = Thread(target=renew, daemon=True)
    heartbeat.start()

    def persist(status):
        with repo.connect() as db:
            profile_pause = (
                status == "WAITING" and row["flow_id"] == AGENT_PREFIX + "ppvvcc"
            )
            if (
                status in ("WAITING", "COMPLETED")
                and row["flow_id"] == AGENT_PREFIX + "ppvvcc"
            ):
                from lead_agent.agents.ppvvcc.nodes import cycles as workroom_cycles

                db.lock_writes()
                workroom_cycles.persist(db, row["tenant_id"], jid, payload, status)
            changed = db.execute(
                "UPDATE studio_job SET status=?,updated=?,payload=? WHERE id=? AND status='RUNNING'",
                (status, now(), dump(payload), jid),
            )
            if not changed.rowcount:
                if status == "FAILED":
                    return
                raise RuntimeError("任务已过期")
            if profile_pause:
                from lead_agent.agents.ppvvcc.role_profiles import observe

                observe(db, row["tenant_id"], jid, payload)
            if "evaluation" in payload:
                value = payload.get("result", payload.get("error", ""))
                actual = value if isinstance(value, str) else dump(value)
                detail = dict(
                    **payload["evaluation"],
                    external=payload["external"],
                    actual=actual[:800],
                )
                db.execute(
                    "UPDATE studio_evaluation SET detail=? WHERE job_id=?",
                    (dump(detail), jid),
                )

    def record(node, params, result, ms, error, **extra):
        nonlocal seq
        entry = dict(
            node=node.id,
            title=node.title,
            kind=node.kind,
            params=params,
            output=result,
            ms=ms,
            error=error,
            **extra,
        )
        with repo.connect() as db:
            changed = db.execute(
                "UPDATE studio_job SET updated=? WHERE id=? AND status='RUNNING'",
                (now(), jid),
            )
            if not changed.rowcount:
                raise RuntimeError("任务已过期")
            db.execute(
                "INSERT INTO studio_step(job_id,seq,detail) VALUES(?,?,?)",
                (jid, seq + 1, dump(entry)),
            )
            seq += 1

    try:
        if row["flow_id"].startswith(AGENT_PREFIX):
            from lead_agent.agent_debug import execute as execute_agent

            execute_agent(service, row, payload, record, persist)
            return True
        if row["flow_id"] == PP_FLOW:
            from lead_agent.agents.ppvvcc_v1.agent import execute

            execute(service, row, payload, record, persist)
            return True
        flow = Definition.model_validate(restore_definition(payload["flow"]))
        ctx = dict(
            job=jid,
            bindings=payload.get("bindings", {}),
            tenant=row["tenant_id"],
            provider=service.model_provider,
            external=payload["external"],
        )
        consumed = db_calls(repo, jid)
        ctx.update(
            repo=repo,
            children=payload.get("children", {}),
            assets=payload.get("assets", {}),
            budget=Budget(service._model_limit - consumed),
        )
        graph = compile_flow(flow, service._saver, ctx, record)
        decision = payload.pop("resume", None)
        config = {"configurable": {"thread_id": jid}, "recursion_limit": 90}
        if decision is not None:
            decisions = payload.get("decisions") or []
            if (
                not isinstance(decision, dict)
                or not decisions
                or any(
                    decisions[-1].get(k) != decision.get(k)
                    for k in ("node", "approved", "comment")
                )
            ):
                raise ValueError("审批记录与恢复指令不一致，已停止执行")
            checkpoint = graph.get_state(config)
            node = decision.get("node")
            pauses = [i for task in checkpoint.tasks for i in task.interrupts]
            if (
                checkpoint.next != (node,)
                or len(pauses) != 1
                or not isinstance(pauses[0].value, dict)
                or pauses[0].value.get("node") != node
                or not isinstance(decision.get("approved"), bool)
                or not any(n.id == node and n.kind == "APPROVAL" for n in flow.nodes)
            ):
                raise ValueError("审批决定与暂停检查点不匹配，已停止恢复")
            data = Command(resume=decision)
        else:
            # 队列状态被误重置时，不能重新执行已发生过外部调用的步骤。
            if (
                seq
                or payload["trace"]
                or payload.get("pending")
                or payload.get("decisions")
                or consumed
                or graph.get_state(config).values
            ):
                raise ValueError("任务已有执行记录或检查点，缺少恢复指令，禁止从头执行")
            data = {"inputs": payload["inputs"], "outputs": {}}
        state = graph.invoke(data, config=config)
        if state.get("__interrupt__"):
            payload["pending"] = state["__interrupt__"][0].value
            persist("WAITING")
        else:
            payload["result"] = state["result"]["result"]
            if "evaluation" in payload:
                ev = payload["evaluation"]
                actual = (
                    payload["result"]
                    if isinstance(payload["result"], str)
                    else dump(payload["result"])
                )
                ev["passed"] = (
                    actual == ev["expected"]
                    if ev["match"] == "exact"
                    else ev["expected"] in actual
                )
            persist("COMPLETED")
    except Exception as exc:
        logging.getLogger(__name__).error(
            "studio_job %s failed: %s", jid, type(exc).__name__
        )
        payload["error"] = (
            str(exc)[:300]
            if type(exc) is ValueError
            else f"{type(exc).__name__}，请检查节点输入和服务配置"
        )
        persist("FAILED")
    finally:
        stop.set()
        heartbeat.join(timeout=1)
    return True
