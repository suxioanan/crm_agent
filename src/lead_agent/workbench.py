"""统一 FastAPI 下的工作台路由。只入队、查询、审核，图由 Worker 执行。"""

import asyncio
import inspect
import json
import textwrap
from pathlib import Path
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from lead_agent.agents.lead_discovery.graph import rule_function
from lead_agent.agents.lead_discovery.schemas import TargetProfile
from lead_agent.agents.lead_discovery.workflows import (
    EXTRA,
    Flow,
    Node,
    WorkflowConflict,
    catalog,
    describe,
    save,
    snapshot,
)
from lead_agent.agents.ppvvcc_v1.graph import FLOW as PP_FLOW
from lead_agent.agents.ppvvcc_v1.graph import NODES as PP_NODES
from lead_agent.repository import DEBUG_PREFIX, IdempotencyConflict, ReviewConflict
from lead_agent.runs import events

ROOT = Path(__file__).resolve().parents[2]


class RunRequest(BaseModel):
    # 调试请求禁止覆盖 tenant、mode、source 和数据源。
    model_config = ConfigDict(extra="forbid")
    profile: TargetProfile
    model: bool = Field(default=False, strict=True)
    preview: Flow | None = None
    expected_version: int | None = None
    request_id: UUID | None = None


class EditRequest(BaseModel):
    revision: str
    flow: Flow


class Decision(BaseModel):
    decision: Literal["approved", "rejected"]
    version: int


# 权限范围由服务端配置决定，不信任前端传入的租户或执行模式。
def install_workbench(app: FastAPI, tenant: str):
    if not tenant.strip() or tenant.startswith(DEBUG_PREFIX):
        raise ValueError("Invalid LEAD_AGENT_WORKBENCH_TENANT")

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") or path == "/" or path.startswith("/assets/"):
            local = {"localhost", "127.0.0.1", "::1", "testserver", "testclient"}
            if (
                not request.client
                or request.client.host not in local
                or request.url.hostname not in local
            ):
                return JSONResponse({"detail": "工作台仅允许本机访问"}, 403)
            origin = request.headers.get("origin")
            if request.method == "POST" and (
                (
                    origin
                    and origin != f"{request.url.scheme}://{request.headers['host']}"
                )
                or request.headers.get("x-workbench") != "local"
            ):
                return JSONResponse({"detail": "请从本机工作台操作"}, 403)
            response = await call_next(request)
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
            )
            response.headers["Cache-Control"] = "no-store"
            return response
        return await call_next(request)

    from lead_agent.agent_debug import install as install_agent_debug
    from lead_agent.agents.ppvvcc_v1.agent import install as install_ppvvcc
    from lead_agent.flow_jobs import install

    install(app, tenant)
    install_ppvvcc(app, tenant)
    install_agent_debug(app, tenant)

    @app.get("/api/debug-agents")
    def debug_agents():
        """只展示有独立调试入口的业务图。统计限定当前工作台租户，排除正式任务。"""
        agent = app.state.agent
        with agent.repository.connect() as db:
            pp = db.execute(
                """SELECT COUNT(*) AS total, MAX(created) AS latest FROM studio_job
                   WHERE tenant_id=? AND flow_id=?""",
                (tenant, PP_FLOW),
            ).one()
            agents = [
                dict(
                    code=PP_FLOW,
                    page="pp",
                    category="历史兼容",
                    description="仅供查看或继续此前的 V1 调试，新增分析请使用 PPVVCC Agent。",
                    input="客户原话、决策人、商机信息",
                    title="旧版分析记录",
                    version=1,
                    nodes=len(PP_NODES),
                    **pp,
                )
            ]
            if not pp["total"]:
                agents = []
            book = catalog(db, tenant)
            if book["code"] in agent.graphs:
                published = book["history"][0]
                leads = db.execute(
                    """SELECT COUNT(*) AS total, MAX(started_at) AS latest FROM agent_run
                       WHERE tenant_id=? AND agent_code=? AND execution_mode='debug'""",
                    (tenant, book["code"]),
                ).one()
                agents.append(
                    dict(
                        code=book["code"],
                        page="leadDebug",
                        category="线索获取",
                        description="从样本企业中搜索候选，提取事实、匹配客户画像并评分，最后由人工审核。",
                        input="目标行业、地区、排除行业",
                        title=book["title"],
                        version=published["version"],
                        nodes=len(published["flow"]["nodes"]),
                        **leads,
                    )
                )
            from lead_agent.agent_registry import PREFIX

            counts = {
                row["flow_id"]: row
                for row in db.execute(
                    """SELECT flow_id,COUNT(*) AS total, MAX(created) AS latest
                   FROM studio_job WHERE tenant_id=? AND flow_id LIKE ? GROUP BY flow_id""",
                    (tenant, PREFIX + "%"),
                )
            }
            for code, spec in agent.debug_agents.items():
                summary = counts.get(PREFIX + code)
                agents.append(
                    dict(
                        **spec.meta,
                        total=summary["total"] if summary else 0,
                        latest=summary["latest"] if summary else None,
                    )
                )
            return sorted(
                agents,
                key=lambda item: (item["page"] == "pp", item["code"] != "ppvvcc"),
            )

    @app.get("/api/workflow")
    def definition():
        with app.state.agent.repository.connect() as db:
            result = catalog(db, tenant)
        lines, line = inspect.getsourcelines(rule_function)
        result["rules"] = {
            key: dict(
                **describe(Node(id=key + "_1", kind=key, x=0, y=0)),
                code=textwrap.dedent("".join(lines)),
                line=line,
            )
            for key in EXTRA
        }
        return result

    @app.post("/api/workflow/{action}")
    def change(action: Literal["draft", "publish", "validate"], body: EditRequest):
        try:
            if action == "validate":
                body.flow.validate_graph()
                return {"ok": True}
            return save(
                app.state.agent.repository,
                tenant,
                body.flow,
                body.revision,
                action == "publish",
            )
        except WorkflowConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/graph")
    def graph():
        agent = app.state.agent
        return dict(
            nodes=agent.observer.nodes,
            tenant=tenant,
            edges=[
                dict(source=e.source, target=e.target)
                for e in agent.graph.get_graph().edges
            ],
            model=agent.model_provider.model_name if agent.model_provider else None,
        )

    @app.get("/api/runs")
    def history():
        with app.state.agent.repository.connect() as db:
            rows = db.execute(
                """SELECT t.task_id,t.trace_id,t.status,t.target_profile,r.execution_mode,
                                r.trigger_source,r.agent_code,r.started_at,COALESCE(w.version,1) AS workflow_version FROM tasks t
                                JOIN agent_run r USING(task_id) LEFT JOIN workflow_snapshot w USING(task_id) WHERE r.tenant_id=?
                                ORDER BY r.started_at DESC,t.task_id DESC""",
                (tenant,),
            )
            return [
                dict(
                    task_id=r["task_id"],
                    trace_id=r["trace_id"],
                    profile=json.loads(r["target_profile"]),
                    created_at=r["started_at"],
                    status=r["status"],
                    execution_mode=r["execution_mode"],
                    trigger_source=r["trigger_source"],
                    agent_code=r["agent_code"],
                    workflow_version=r["workflow_version"],
                )
                for r in rows
            ]

    # 工作台和业务接口走同一个 enqueue_task，调试数据固定使用独立租户空间。
    @app.post("/api/runs", status_code=202)
    def start(body: RunRequest, request: Request):
        agent = app.state.agent
        if body.preview:
            try:
                body.preview.validate_graph()
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if body.model and not agent.model_provider:
            raise HTTPException(422, "请先为 API 和 Worker 启用模型")
        try:
            token = body.request_id or uuid4()
            namespace = uuid5(NAMESPACE_URL, f"crm-agent/{tenant}/{token}")
            task, _ = agent.enqueue_task(
                DEBUG_PREFIX + str(namespace),
                body.profile.model_dump(mode="json"),
                str(token),
                request.state.trace_id,
                debug_owner=tenant,
                use_model=body.model,
                operator_id="local",
                preview=body.preview,
                expected_workflow=body.expected_version,
            )
        except (WorkflowConflict, IdempotencyConflict) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"task_id": task["task_id"], "status": task["status"]}

    def resolve(task_id):
        with app.state.agent.repository.connect() as db:
            row = db.execute(
                """SELECT t.tenant_id AS namespace,r.* FROM agent_run r
                              JOIN tasks t USING(task_id) WHERE r.task_id=? AND r.tenant_id=?""",
                (task_id, tenant),
            ).first()
        if not row:
            raise HTTPException(404, "找不到该租户的运行记录")
        return row

    @app.get("/api/runs/{task_id}")
    def detail(task_id: str):
        agent = app.state.agent
        run = resolve(task_id)
        task = agent.get_task(task_id, run["namespace"])
        task.update(dict(run))
        task.pop("namespace")
        task["workflow_version"], flow = snapshot(agent.repository, task_id)
        return dict(
            task=task,
            workflow=flow,
            events=events(agent.repository, task_id, tenant),
            items=agent.list_review_items(task_id, run["namespace"]),
        )

    @app.post("/api/runs/{task_id}/review/{item_id}")
    def review(task_id: str, item_id: str, body: Decision):
        agent = app.state.agent
        run = resolve(task_id)
        if run["execution_mode"] != "debug" or not run["namespace"].startswith(
            DEBUG_PREFIX
        ):
            raise HTTPException(403, "业务记录只读，请在业务系统中审核")
        if (
            agent.repository.get_review_item_task_id(item_id, run["namespace"])
            != task_id
        ):
            raise HTTPException(404, "审核项不属于本任务")
        try:
            agent.submit_review(
                item_id=item_id,
                tenant_id=run["namespace"],
                reviewer_id="local",
                decision=body.decision,
                comment=None,
                expected_version=body.version,
                idempotency_key=f"{item_id}:{body.version}",
                crm_action="create_or_update",
                defer_resume=True,
            )
        except (ReviewConflict, IdempotencyConflict, ValueError) as exc:
            raise HTTPException(409, "审核项已更新或任务正在执行，请刷新重试") from exc
        return detail(task_id)

    # 按递增事件号推送；暂停、结束或失败时通知前端重新读取业务状态。
    @app.get("/api/runs/{task_id}/events")
    async def subscribe(task_id: str, request: Request, after: int = 0):
        run = await asyncio.to_thread(resolve, task_id)
        repo = app.state.agent.repository

        async def stream():
            last = request.headers.get("last-event-id", "")
            cursor = (
                max(after, int(last)) if last.isdecimal() and len(last) < 19 else after
            )
            previous = None
            while not await request.is_disconnected():
                task = await asyncio.to_thread(repo.get_task, task_id, run["namespace"])
                if task["status"] != previous:
                    previous = task["status"]
                    yield (
                        "data: "
                        + json.dumps({"kind": "status", "status": previous})
                        + "\n\n"
                    )
                rows = await asyncio.to_thread(events, repo, task_id, tenant, cursor)
                for row in rows:
                    cursor = row["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
                if previous not in ("QUEUED", "RUNNING", "CANCEL_REQUESTED"):
                    job = await asyncio.to_thread(repo.get_task_job, task_id)
                    if not job or job["status"] != "PROCESSING":
                        if await asyncio.to_thread(
                            events, repo, task_id, tenant, cursor
                        ):
                            continue
                        yield 'data: {"kind":"idle"}\n\n'
                        return
                await asyncio.sleep(0.35 if previous == "QUEUED" else 0.15)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    dist = ROOT / "frontend/dist"
    if (dist / "index.html").exists():
        app.mount("/", StaticFiles(directory=dist, html=True), name="workbench")
