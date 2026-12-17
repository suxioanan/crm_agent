"""注册图统一运行协议。客户端只传编码、业务输入及中断答复，不传可执行定义。"""

import hashlib
import json
from datetime import datetime, timezone
from time import perf_counter
from types import SimpleNamespace
from uuid import UUID

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from jsonschema import Draft202012Validator
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, ValidationError
from referencing import Registry

from lead_agent.agent_registry import PREFIX


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    revision: str
    inputs: dict


class Resume(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str
    answers: dict


def fetch(db, tenant, code, jid):
    row = db.execute(
        "SELECT * FROM studio_job WHERE tenant_id=? AND flow_id=? AND id=?",
        (tenant, PREFIX + code, jid),
    ).first()
    if not row:
        raise HTTPException(404, "未找到此 Agent 的调试任务")
    return dict(row)


def check_size(value):
    try:
        size = len(dump(value).encode())
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "无效 JSON 输入") from exc
    if size > 131072:
        raise HTTPException(422, "单次调试输入不能超过 128 KB")


def install(app, tenant):
    from lead_agent.agents.ppvvcc import role_profiles
    from lead_agent.agents.ppvvcc.nodes import cycles as workroom_cycles

    workroom_cycles.install(app, tenant)

    role_profiles.install(app, tenant)

    def service():
        return app.state.agent

    def get(code):
        spec = service().debug_agents.get(code)
        if not spec:
            raise HTTPException(404, "未注册的调试 Agent")
        return spec

    @app.get("/api/debug-agents/{code}")
    def definition(code: str):
        spec = get(code)
        return dict(
            **spec.meta,
            graph=spec.graph,
            revision=spec.revision,
            model=getattr(service().model_provider, "model_name", None)
            if spec.cls.uses_model
            else None,
        )

    @app.get("/api/debug-agents/{code}/runs")
    def history(code: str):
        get(code)
        with service().repository.connect() as db:
            return [
                dict(x)
                for x in db.execute(
                    """SELECT id,created,updated,status,version FROM studio_job
                WHERE tenant_id=? AND flow_id=? ORDER BY updated DESC LIMIT 100""",
                    (tenant, PREFIX + code),
                )
            ]

    @app.post("/api/debug-agents/{code}/runs", status_code=202)
    def launch(code: str, body: Start):
        with service().repository.connect() as db:
            db.lock_writes()
            return enqueue(db, code, body)

    def enqueue(db, code, body, trigger=None):
        spec = get(code)
        if spec.revision != body.revision:
            raise HTTPException(409, "Agent 已更新，请刷新后重新提交")
        if spec.meta.get("requires_model") and not service().model_provider:
            raise HTTPException(409, "此业务图需在 API 和 Worker 同时启用模型")
        check_size(body.inputs)
        try:
            inputs = spec.parse(body.inputs)
            check_size(inputs)
        except ValidationError as exc:
            raise HTTPException(
                422,
                "；".join(
                    ".".join(map(str, x["loc"])) + " " + x["msg"]
                    for x in exc.errors()[:5]
                ),
            ) from exc
        jid = (
            "ag_"
            + hashlib.sha256(
                dump([tenant, code, str(body.request_id)]).encode()
            ).hexdigest()[:32]
        )
        data = dict(
            **({"trigger": trigger} if trigger else {}),
            inputs=inputs,
            revision=spec.revision,
            graph=spec.graph,
            decisions=[],
            model=getattr(service().model_provider, "model_name", None)
            if spec.cls.uses_model
            else None,
        )
        old = db.execute(
            "SELECT payload FROM studio_job WHERE id=? AND tenant_id=? AND flow_id=?",
            (jid, tenant, PREFIX + code),
        ).first()
        if old:
            prev = json.loads(old["payload"])
            if prev["inputs"] != inputs or prev["revision"] != spec.revision:
                raise HTTPException(409, "提交编号已用于不同输入")
        else:
            prepare = getattr(spec.cls, "prepare_context", None)
            if prepare:
                try:
                    data["supplement"] = prepare(tenant, inputs)
                except (ValueError, OSError) as exc:
                    raise HTTPException(
                        422,
                        "商机历史档案无法加载，请检查租户、商机、归属、时间及文件格式",
                    ) from exc
            if code == "ppvvcc":
                data.setdefault("supplement", {})
                data["started_at"] = now()
                workroom_cycles.prepare(db, tenant, data)
                data.setdefault("supplement", {}).update(
                    role_profiles.snapshot(db, tenant, inputs, data["supplement"])
                )
            db.execute(
                """INSERT INTO studio_job(id,tenant_id,flow_id,version,title,status,created,updated,payload)
            VALUES(?,?,?,?,?,'QUEUED',?,?,?)""",
                (
                    jid,
                    tenant,
                    PREFIX + code,
                    spec.meta["version"],
                    spec.meta["title"],
                    now(),
                    now(),
                    dump(data),
                ),
            )
        return {"id": jid}

    from lead_agent.agents.ppvvcc.adapters import yunke as yunke_review

    yunke_review.install(app, tenant, enqueue, get)

    @app.get("/api/debug-agents/{code}/runs/{jid}")
    def detail(code: str, jid: str):
        spec = get(code)
        with service().repository.connect() as db:
            row = fetch(db, tenant, code, jid)
            data = json.loads(row.pop("payload"))
            steps = [
                json.loads(s["detail"])
                for s in db.execute(
                    "SELECT detail FROM studio_step WHERE job_id=? ORDER BY seq", (jid,)
                )
            ]
            return {
                **row,
                **data,
                "trace": steps,
                "compatible": data["revision"] == spec.revision,
            }

    @app.post("/api/debug-agents/{code}/runs/{jid}/resume", status_code=202)
    def resume(code: str, jid: str, body: Resume):
        spec = get(code)
        check_size(body.answers)
        with service().repository.connect() as db:
            db.lock_writes()
            row = fetch(db, tenant, code, jid)
            data = json.loads(row["payload"])
            if (
                row["status"] != "WAITING"
                or data.get("token") != body.token
                or spec.revision != data["revision"]
            ):
                raise HTTPException(409, "代码或暂停点已变化，请刷新记录")
            if set(body.answers) != {p["id"] for p in data["pending"]}:
                raise HTTPException(422, "请逐项回答当前中断")
            for item in data["pending"]:
                if item["schema"]:
                    validator = Draft202012Validator(
                        item["schema"], registry=Registry()
                    )
                    error = next(validator.iter_errors(body.answers[item["id"]]), None)
                    if error:
                        raise HTTPException(
                            422, error.json_path + " " + error.message[:200]
                        )
                validate_reply = getattr(spec.cls, "validate_reply", None)
                if validate_reply:
                    try:
                        validate_reply(
                            item["node"], body.answers[item["id"]], data["state"]
                        )
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)[:480]) from exc
                if code == "ppvvcc":
                    if body.answers[item["id"]].get("action") not in (
                        "保留草稿",
                        "资料已变更，停止本轮",
                    ):
                        workroom_cycles.check(db, tenant, data)
                    role_profiles.before_resume(
                        db, tenant, jid, data, item, body.answers[item["id"]]
                    )
            data["resume"] = body.answers
            data["decisions"].append(
                dict(token=body.token, answers=body.answers, at=now())
            )
            db.execute(
                "UPDATE studio_job SET status='QUEUED',updated=?,payload=? WHERE id=?",
                (now(), dump(data), jid),
            )
        return {"id": jid}


class Calls(BaseCallbackHandler):
    """仅采集 LangChain 事件中的提示、耗时和用量，不保存客户端配置。"""

    def __init__(self):
        self.calls = []

    def on_chat_model_start(
        self, serialized, messages, *, run_id, metadata=None, **kwargs
    ):
        self.calls.append(
            dict(
                id=str(run_id),
                node=(metadata or {}).get("langgraph_node"),
                model=(metadata or {}).get("ls_model_name"),
                start=perf_counter(),
                prompt=[
                    [
                        dict(
                            role={"human": "user", "ai": "assistant"}.get(
                                m.type, m.type
                            ),
                            content=m.content,
                        )
                        for m in batch
                    ]
                    for batch in messages
                ],
            )
        )

    def on_llm_end(self, response, *, run_id, **kwargs):
        for c in self.calls:
            if c["id"] == str(run_id):
                c["ms"] = round((perf_counter() - c.pop("start")) * 1000, 2)
                msg = getattr(response.generations[0][0], "message", None)
                c["usage"] = getattr(msg, "usage_metadata", None)
                c["response"] = getattr(msg, "content", None)
                break

    def on_llm_error(self, error, *, run_id, **kwargs):
        for c in self.calls:
            if c["id"] == str(run_id):
                c["error"] = type(error).__name__
                c["ms"] = round((perf_counter() - c.pop("start")) * 1000, 2)
                break


def pauses(snapshot):
    return [
        dict(
            id=i.id,
            node=t.name,
            value=jsonable_encoder(i.value),
            schema=i.response_schema,
        )
        for t in snapshot.tasks
        for i in t.interrupts
    ]


def execute(service, row, data, record, persist):
    """只从服务端注册表构图。已入队任务遇到新版本时拒绝用新图解释旧状态。"""
    code = row["flow_id"][len(PREFIX) :]
    spec = service.debug_agents.get(code)
    if not spec or spec.revision != data["revision"]:
        raise ValueError("Worker 的 Agent 版本不匹配，请同步代码并重新启动")
    provider = service.model_provider if data.get("model") else None
    if data.get("model") and getattr(provider, "model_name", None) != data["model"]:
        raise ValueError("Worker 模型配置与提交时不一致，请检查两端的环境配置")
    graph = spec.compile(service._saver, provider)
    calls = Calls()
    config = {
        "configurable": {"thread_id": row["id"]},
        "callbacks": [calls],
        "recursion_limit": 100,
    }
    before = graph.get_state(config)
    if "resume" in data:
        if (
            not before.config
            or before.config["configurable"].get("checkpoint_id") != data["checkpoint"]
            or pauses(before) != data["pending"]
            or not before.interrupts
        ):
            raise ValueError("运行记录与 LangGraph 检查点不一致")
        arg = Command(resume=data.pop("resume"))
        data.pop("pending")
        data.pop("token")
    else:
        if before.created_at or before.values or data.get("checkpoint"):
            raise ValueError("禁止重复启动已有检查点的任务")
        arg = {**data["inputs"], **data.get("supplement", {})}
    names = {n["id"]: n["title"] for n in spec.graph["nodes"]}
    started = {}
    checkpoint = None
    for mode, event in graph.stream(
        arg, config=config, stream_mode=["tasks", "checkpoints"]
    ):
        if mode == "checkpoints":
            checkpoint = dict(
                id=event["config"]["configurable"]["checkpoint_id"],
                values=jsonable_encoder(event["values"]),
                next=event["next"],
            )
            continue
        tid = event["id"]
        node = event["name"]
        if "input" in event:
            started[tid] = (perf_counter(), jsonable_encoder(event["input"]))
            continue
        start, params = started.pop(tid, (perf_counter(), {}))
        error = event.get("error")
        related = [c for c in calls.calls if c["node"] == node and "start" not in c]
        calls.calls = [c for c in calls.calls if c not in related]
        record(
            SimpleNamespace(id=node, title=names.get(node, node), kind="AGENT"),
            params,
            jsonable_encoder(event.get("result")),
            round((perf_counter() - start) * 1000, 2),
            type(error).__name__ if error else None,
            checkpoint=checkpoint,
            interrupts=jsonable_encoder(event.get("interrupts", [])),
            calls=related,
        )
    snapshot = graph.get_state(config)
    data["state"] = jsonable_encoder(snapshot.values)
    data["checkpoint"] = snapshot.config["configurable"]["checkpoint_id"]
    data["next"] = list(snapshot.next)
    pending = pauses(snapshot)
    if pending:
        data["pending"] = pending
        data["token"] = hashlib.sha256(
            dump([data["checkpoint"], pending, len(data["decisions"])]).encode()
        ).hexdigest()
        persist("WAITING")
    elif not snapshot.next:
        data["result"] = jsonable_encoder(spec.result(snapshot.values))
        persist("COMPLETED")
    else:
        raise ValueError("未找到可恢复的中断")
