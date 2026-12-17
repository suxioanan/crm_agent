"""本地 PPVVCC 调试接口与 Worker 入口。API 只提交命令，Worker 持有执行权。"""

import json
import os
from types import SimpleNamespace
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from langgraph.types import Command
from pydantic import Field

from lead_agent.agents.ppvvcc_v1.graph import (
    FLOW,
    NODES,
    Assessment,
    Case,
    Evidence,
    Form,
    build,
    describe,
    now,
)
from lead_agent.agents.ppvvcc_v1.review import review
from lead_agent.llm import structured_prompt


class Reply(Evidence):
    project: str = Field(min_length=1, max_length=80)


class Start(Form):
    request_id: UUID
    case: Case


class Resume(Form):
    checkpoint: str = Field(min_length=1, max_length=100)
    action: Literal["approve", "revise", "stop", "submit", "accept", "reject"]
    comment: str = Field(default="", max_length=500)
    primary: str = Field(default="", max_length=2)
    reply: Reply | None = None
    semantic: bool = Field(default=False, strict=True)


def dump(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False)


def fetch(db, tenant, jid):
    row = db.execute(
        "SELECT * FROM studio_job WHERE id=? AND tenant_id=? AND flow_id=?",
        (jid, tenant, FLOW),
    ).first()
    if not row:
        raise HTTPException(404, "未找到此 PPVVCC 调试记录")
    return dict(row)


def install(app, tenant):
    def service():
        return app.state.agent

    @app.get("/api/ppvvcc")
    def definition():
        return {
            **describe(),
            "model": getattr(service().model_provider, "model_name", None),
        }

    @app.get("/api/ppvvcc/runs")
    def runs():
        with service().repository.connect() as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT id,title,status,created,updated FROM studio_job
            WHERE tenant_id=? AND flow_id=? ORDER BY updated DESC LIMIT 100""",
                    (tenant, FLOW),
                )
            ]

    @app.post("/api/ppvvcc/runs", deprecated=True)
    def start(body: Start):
        if os.getenv("LEAD_AGENT_ALLOW_LEGACY_PP_START") != "1":
            raise HTTPException(
                410, "V1 仅保留历史记录与恢复。请从调试列表进入 PPVVCC Agent V2。"
            )
        jid = "pp_" + body.request_id.hex
        case = body.case.model_dump()
        with service().repository.connect() as db:
            db.lock_writes()
            row = db.execute(
                "SELECT tenant_id,payload,flow_id FROM studio_job WHERE id=?", (jid,)
            ).first()
            if row:
                if (
                    row["tenant_id"] != tenant
                    or row["flow_id"] != FLOW
                    or json.loads(row["payload"])["case"] != case
                ):
                    raise HTTPException(409, "本次提交编号已使用")
                return {"id": jid}
            if case["external"] and not service().model_provider:
                raise HTTPException(409, "服务端尚未启用模型")
            db.execute(
                """INSERT INTO studio_job(id,tenant_id,flow_id,version,title,status,created,updated,payload)
                VALUES(?,?,?,1,?,'QUEUED',?,?,?)""",
                (
                    jid,
                    tenant,
                    FLOW,
                    case["project"],
                    now(),
                    now(),
                    dump(dict(case=case, history=[])),
                ),
            )
        return {"id": jid}

    @app.get("/api/ppvvcc/runs/{jid}")
    def detail(jid: str):
        with service().repository.connect() as db:
            row = fetch(db, tenant, jid)
            data = json.loads(row.pop("payload"))
            steps = [
                json.loads(x["detail"])
                for x in db.execute(
                    "SELECT detail FROM studio_step WHERE job_id=? ORDER BY seq", (jid,)
                )
            ]
            calls = [
                dict(r)
                for r in db.execute(
                    "SELECT node,model,input_tokens,output_tokens,duration_ms,status FROM studio_usage WHERE job_id=? AND tenant_id=? ORDER BY created,id",
                    (jid, tenant),
                )
            ]
            # 旧版中断只存了一句提示。用已有原话补算说明，不改写旧状态或触发外部调用。
            if (
                row["status"] == "WAITING"
                and data.get("pending", {}).get("node") == "collect"
            ):
                last = next((x for x in reversed(steps) if x["node"] == "verify"), None)
                if (
                    last
                    and not last["output"].get("check", {}).get("checks")
                    and not last["output"].get("check", {}).get("eligible")
                ):
                    params = last["params"]
                    preview = review(
                        params["case"], params["task"], params["reply"], False, {}
                    )
                    if not preview["eligible"]:
                        data["review_preview"] = preview
            return {**row, **data, "trace": steps, "calls": calls}

    @app.post("/api/ppvvcc/runs/{jid}/resume")
    def resume(jid: str, body: Resume):
        with service().repository.connect() as db:
            db.lock_writes()
            row = fetch(db, tenant, jid)
            data = json.loads(row["payload"])
            pending = data.get("pending", {})
            allowed = {
                "approve": {"approve", "revise", "stop"},
                "collect": {"submit"},
                "accept": {"accept", "reject"},
            }
            if (
                row["status"] != "WAITING"
                or data.get("checkpoint") != body.checkpoint
                or body.action not in allowed.get(pending.get("node"), set())
            ):
                raise HTTPException(409, "检查点已变化或操作不适用，请刷新")
            if body.action == "submit":
                reply = body.reply
                if not reply or reply.project != data["case"]["project"]:
                    raise HTTPException(422, "请提交本项目的新证据")
                if any(e["key"] == reply.key for e in data["case"]["evidence"]) or any(
                    e.get("ref") == reply.key for e in data["history"]
                ):
                    raise HTTPException(409, "此证据编号已经使用")
                if body.semantic and not service().model_provider:
                    raise HTTPException(409, "请先启用模型服务，或明确选择离线复检。")
                value = {**reply.model_dump(), "_semantic": body.semantic}
            else:
                if body.action == "revise" and (
                    body.primary not in pending["gaps"] or not body.comment
                ):
                    raise HTTPException(422, "请指定待跟进维度及修订后的行动")
                if body.action == "reject" and not body.comment:
                    raise HTTPException(422, "请说明退回原因")
                value = dict(
                    action=body.action,
                    comment=body.comment if body.action != "approve" else "",
                    primary=body.primary if body.action == "revise" else "",
                )
            data["resume"] = value
            data["history"].append(
                dict(
                    node=pending["node"],
                    checkpoint=body.checkpoint,
                    action=body.action,
                    ref=value.get("key"),
                    at=now(),
                )
            )
            db.execute(
                "UPDATE studio_job SET status='QUEUED',updated=?,payload=? WHERE id=?",
                (now(), dump(data), jid),
            )
        return {"id": jid}


def execute(service, row, data, record, persist):
    """校验实际中断点及线程再恢复，禁止在缺失检查点时从头重复推理。"""
    jid = row["id"]
    model = dict(
        job=jid,
        node="assess",
        exchanges=[],
        repo=service.repository,
        provider=service.model_provider,
        tenant=row["tenant_id"],
    )
    titles = {fn.__name__: title for fn, title, _ in NODES}

    def trace(node, inputs, output, ms, error):
        if node == "assess" and inputs["case"]["external"]:
            inputs = {
                **inputs,
                "request": structured_prompt(inputs["prompt"]["user"], Assessment),
            }
        record(
            SimpleNamespace(id=node, title=titles[node], kind="PPVVCC"),
            inputs,
            output,
            ms,
            error,
            **({"exchange": model["exchanges"].pop()} if model["exchanges"] else {}),
        )

    with service.repository.connect() as db:
        calls = db.execute(
            "SELECT COUNT(*) AS n FROM studio_usage WHERE job_id=?", (jid,)
        ).one()["n"]
    graph = build(
        {"id": jid, "model": model, "calls": calls, "limit": service._model_limit},
        service._saver,
        trace,
    )
    config = {"configurable": {"thread_id": jid}}
    before = graph.get_state(config)
    if "resume" in data:
        pauses = [i for task in before.tasks for i in task.interrupts]
        if (
            not before.config
            or before.config["configurable"].get("checkpoint_id") != data["checkpoint"]
            or len(pauses) != 1
            or pauses[0].value != data["pending"]
            or before.next != (data["pending"]["node"],)
        ):
            raise ValueError("当前检查点与已确认的暂停节点不一致")
        arg = Command(resume=data.pop("resume"))
        data.pop("pending")
    else:
        if before.values or data.get("checkpoint") or data["history"]:
            raise ValueError("已有执行记录，禁止重新开始")
        arg = {"case": Case.model_validate(data["case"]).model_dump()}
    graph.invoke(arg, config=config)
    snapshot = graph.get_state(config)
    data["checkpoint"] = snapshot.config["configurable"]["checkpoint_id"]
    data["next"] = list(snapshot.next)
    pauses = [i for task in snapshot.tasks for i in task.interrupts]
    if len(pauses) == 1:
        data["pending"] = pauses[0].value
        persist("WAITING")
    elif not snapshot.next and "result" in snapshot.values:
        data["result"] = snapshot.values["result"]
        persist("COMPLETED")
    else:
        raise ValueError("图未正常结束或出现未知中断")
