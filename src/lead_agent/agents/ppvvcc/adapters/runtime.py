"""正式服务只处理推理请求。独立运行表，不初始化调试仓储、工作台或业务状态机。"""

import hashlib
import hmac
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import (
    Column,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    inspect,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from lead_agent.agents.ppvvcc.adapters.continuation import (
    execute_thread,
    manifest,
    validate_source,
)
from lead_agent.agents.ppvvcc.adapters.production import (
    ResumeRequest,
    RunRequest,
    analyze,
    score_policy,
)
from lead_agent.database import business_engine, open_checkpointer, setup_lock
from lead_agent.llm import configured_extraction_provider
from lead_agent.schema import BODY, OPTIONS

logger = logging.getLogger(__name__)

# 不引用 studio_job。即使两个模式误配到同一实例，也不会互相消费任务。
runs = Table(
    "inference_run",
    MetaData(),
    Column("id", String(36), primary_key=True),
    Column("tenant", String(128), nullable=False),
    Column("dedup", String(64), nullable=False, unique=True),
    Column("fingerprint", String(64), nullable=False),
    Column("status", String(16), nullable=False),
    Column("created", Integer, nullable=False),
    Column("deadline", Integer),
    Column("request", BODY),
    Column("receipt", BODY, nullable=False),
    Column("result", BODY),
    Column("error", String(80)),
    Index("ix_inference_queue", "tenant", "status", "created"),
    **OPTIONS,
)


def encode(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class RunStore:
    """受理和领取分别使用短事务。模型执行期间不持有数据库锁。"""

    def __init__(self, target, options):
        self.engine = business_engine(target, options)
        self.options = options
        self.checkpoint_target = (
            Path(str(target) + ".threads") if self.engine.name == "sqlite" else target
        )
        if options.auto_init:
            with setup_lock(self.engine) as conn:
                runs.create(conn, checkfirst=True)
        elif not inspect(self.engine).has_table(runs.name):
            self.engine.dispose()
            raise RuntimeError(
                "未初始化 inference_run，请在 IS_MOCK=false 时执行 db-upgrade"
            )

    def saver(self):
        return open_checkpointer(
            self.checkpoint_target, self.engine, self.options.auto_init
        )

    @staticmethod
    def public(receipt):
        return {k: v for k, v in receipt.items() if not k.startswith("_")}

    def source(self, db, req, source_id, resuming=False):
        row = db.execute(
            select(runs.c.status, runs.c.receipt, runs.c.result).where(
                runs.c.tenant == req.tenant_id, runs.c.id == source_id
            )
        ).first()
        if not row:
            raise HTTPException(404, "未找到来源执行")
        if row.status not in (
            ("WAITING",) if resuming else ("COMPLETED", "WAITING", "RESUMED")
        ):
            raise HTTPException(409, "来源执行未就绪或已恢复")
        prior = json.loads(row.receipt)
        result = json.loads(row.result) if row.result else None
        delta = validate_source(req, prior, result, resuming)
        return prior, result, delta

    def submit(self, key, req, parent=None):
        payload = encode(req.model_dump(mode="json", exclude_none=True))
        if len(payload.encode()) > 512 * 1024:
            raise HTTPException(413, "授权快照超过 512 KiB")
        fingerprint = digest(encode([parent, payload])) if parent else digest(payload)
        dedup = digest(encode([req.tenant_id, key]))
        rid = str(uuid4())
        receipt = dict(
            run_id=rid,
            request_id=key,
            tenant_id=req.tenant_id,
            subject_id=req.subject_id,
            snapshot_id=req.snapshot_id,
            snapshot_version=req.snapshot_version,
            operation=req.operation,
            _manifest=manifest(req),
            thread_id=rid,
        )

        def replay(row):
            if row.fingerprint != fingerprint:
                raise HTTPException(409, "相同请求号已绑定其他输入")
            return self.public(json.loads(row.receipt))

        existing = select(runs.c.fingerprint, runs.c.receipt).where(
            runs.c.dedup == dedup, runs.c.tenant == req.tenant_id
        )
        try:
            with self.engine.begin() as db:
                if db.dialect.name == "sqlite":
                    db.exec_driver_sql("BEGIN IMMEDIATE")
                elif parent:
                    db.execute(
                        select(runs.c.id)
                        .where(runs.c.id == parent, runs.c.tenant == req.tenant_id)
                        .with_for_update()
                    )
                old = db.execute(existing).first()
                if old:
                    return replay(old)
                if req.confirmed_history:
                    self.source(db, req, req.confirmed_history.run_id)
                if parent:
                    prior, _, _ = self.source(db, req, parent, True)
                    receipt.update(
                        parent_run_id=parent,
                        thread_id=prior["thread_id"],
                        _checkpoint=prior["_checkpoint"],
                    )
                    changed = db.execute(
                        update(runs)
                        .where(
                            runs.c.id == parent,
                            runs.c.tenant == req.tenant_id,
                            runs.c.status == "WAITING",
                        )
                        .values(
                            status="RESUMED",
                            receipt=encode({**prior, "next_run_id": rid}),
                        )
                    )
                    if changed.rowcount != 1:
                        raise HTTPException(409, "已有恢复任务")
                db.execute(
                    runs.insert().values(
                        id=rid,
                        tenant=req.tenant_id,
                        dedup=dedup,
                        fingerprint=fingerprint,
                        status="QUEUED",
                        created=int(time.time()),
                        request=payload,
                        receipt=encode(receipt),
                    )
                )
        except IntegrityError:
            with self.engine.connect() as db:
                old = db.execute(existing).first()
                if not old:
                    raise
                return replay(old)
        return self.public(receipt)

    def release_parent(self, db, child):
        """恢复任务失败时释放原等待点。超时的迟到结果不能覆盖新分支。"""
        parent = child.get("parent_run_id")
        if parent:
            row = db.execute(
                select(runs.c.receipt).where(
                    runs.c.id == parent,
                    runs.c.tenant == child["tenant_id"],
                    runs.c.status == "RESUMED",
                )
            ).first()
            if row:
                prior = json.loads(row.receipt)
                if prior.pop("next_run_id", None) == child["run_id"]:
                    db.execute(
                        update(runs)
                        .where(runs.c.id == parent, runs.c.status == "RESUMED")
                        .values(status="WAITING", receipt=encode(prior))
                    )

    def read(self, tenant, jid):
        with self.engine.connect() as db:
            row = db.execute(
                select(
                    runs.c.receipt, runs.c.status, runs.c.result, runs.c.error
                ).where(runs.c.tenant == tenant, runs.c.id == jid)
            ).first()
        if not row:
            raise HTTPException(404, "未找到运行")
        return dict(
            **self.public(json.loads(row.receipt)),
            status=row.status,
            result=json.loads(row.result) if row.result else None,
            error=row.error,
        )

    def claim(self, tenant, seconds):
        now = int(time.time())
        with self.engine.begin() as db:
            expired = select(runs.c.id, runs.c.receipt).where(
                runs.c.tenant == tenant,
                runs.c.status == "RUNNING",
                runs.c.deadline <= now,
            )
            for lost in db.execute(expired).all():
                failed = db.execute(
                    update(runs)
                    .where(runs.c.id == lost.id, runs.c.status == "RUNNING")
                    .values(status="FAILED", error="EXECUTION_TIMEOUT", request=None)
                )
                if failed.rowcount:
                    self.release_parent(db, json.loads(lost.receipt))
            query = (
                select(runs.c.id, runs.c.request, runs.c.receipt)
                .where(runs.c.tenant == tenant, runs.c.status == "QUEUED")
                .order_by(runs.c.created, runs.c.id)
                .limit(1)
            )
            if db.dialect.name != "sqlite":
                query = query.with_for_update(skip_locked=True)
            row = db.execute(query).first()
            if row:
                changed = db.execute(
                    update(runs)
                    .where(runs.c.id == row.id, runs.c.status == "QUEUED")
                    .values(status="RUNNING", deadline=now + seconds)
                )
                if changed.rowcount == 1:
                    return row
        return None

    def process_one(self, settings, provider):
        row = self.claim(settings.run_tenant, settings.task_max_execution_seconds)
        if not row:
            return False
        result = None
        error = None
        receipt = json.loads(row.receipt)
        status = "COMPLETED"
        try:
            budget = Budget(provider, settings)
            req = (
                ResumeRequest if receipt.get("parent_run_id") else RunRequest
            ).model_validate_json(row.request)
            if req.tenant_id != settings.run_tenant:
                raise ValueError("租户不匹配")
            policy = score_policy(provider.model_name)
            baseline = None
            if req.confirmed_history:
                with self.engine.connect() as db:
                    _, prior, delta = self.source(db, req, req.confirmed_history.run_id)
                if prior.get("score_policy") != policy:
                    delta["scope_changed"] = True
                baseline = (prior, delta, req.confirmed_history.dimensions)
            if req.wait_for_evidence:
                with self.saver() as saver:
                    answer = execute_thread(req, budget, receipt, saver, baseline)
                if "resume_token" in answer:
                    status = "WAITING"
            else:
                answer = analyze(req, budget, baseline)
            budget.check_time()
            result = encode(
                dict(
                    **answer,
                    model=provider.model_name,
                    model_calls=budget.calls,
                )
            )
        except TimeoutError:
            error = "EXECUTION_TIMEOUT"
        except Exception as exc:
            # 供应商异常可能含原文、凭据，不将错误正文暴露给调用方。
            logger.error("推理失败 run=%s type=%s", row.id, type(exc).__name__)
            error = "INFERENCE_FAILED"
        with self.engine.begin() as db:
            updated = db.execute(
                update(runs)
                .where(runs.c.id == row.id, runs.c.status == "RUNNING")
                .values(
                    status="FAILED" if error else status,
                    receipt=encode(receipt),
                    result=result,
                    error=error,
                    request=None,
                )
            )
            if error and updated.rowcount:
                self.release_parent(db, receipt)
        return True


class Budget:
    """每次执行独立限制调用次数与总时长。"""

    def __init__(self, provider, settings):
        self.model_name = provider.model_name
        self.model = (
            provider.for_workroom()
            if hasattr(type(provider), "for_workroom")
            else provider
        )
        self.calls = 0
        self.limit = settings.model_max_calls_per_task
        self.deadline = time.monotonic() + settings.task_max_execution_seconds

    def check_time(self):
        if time.monotonic() >= self.deadline:
            raise TimeoutError

    def generate_structured(self, **kwargs):
        self.check_time()
        if self.calls >= self.limit:
            raise ValueError("模型调用次数超限")
        self.calls += 1
        return self.model.generate_structured(**kwargs)


def require_runtime(settings):
    if settings.is_mock or not settings.run_tenant or len(settings.run_tenant) > 128:
        raise ValueError("正式模式需要 IS_MOCK=false 和 LEAD_AGENT_RUN_TENANT")
    if not settings.llm_extraction_enabled:
        raise ValueError("正式模式需启用 LEAD_AGENT_LLM_EXTRACTION_ENABLED")


def create_runtime(settings, db=None):
    """一个部署绑定一个租户。服务令牌验证 Go 调用方，上游仍须核验对象级授权。"""
    require_runtime(settings)
    if (
        len(settings.run_token) < 32
        or not settings.run_token.isascii()
        or any(x.isspace() for x in settings.run_token)
    ):
        raise ValueError("LEAD_AGENT_RUN_TOKEN 需要至少 32 位非空白 ASCII 字符")

    @asynccontextmanager
    async def lifespan(app):
        store = RunStore(settings.storage(db)[0], settings.db_options)
        app.state.store = store
        try:
            yield
        finally:
            store.engine.dispose()

    app = FastAPI(
        title="COS Inference",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/runs"):
            if not hmac.compare_digest(
                request.headers.get("authorization", "").encode(),
                ("Bearer " + settings.run_token).encode(),
            ):
                return JSONResponse({"detail": "服务认证失败"}, 401)
            if request.method == "POST" and len(await request.body()) > 512 * 1024:
                return JSONResponse({"detail": "请求过大"}, 413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse(
            {
                "detail": [
                    {"loc": list(e["loc"]), "type": e["type"]} for e in exc.errors()
                ]
            },
            422,
        )

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "production", "is_mock": False}

    @app.post("/runs", status_code=202)
    def submit(
        body: RunRequest,
        x_request_id: str = Header(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$"),
    ):
        if body.tenant_id != settings.run_tenant:
            raise HTTPException(403, "服务身份与租户不匹配")
        return app.state.store.submit(x_request_id, body)

    @app.post("/runs/{run_id}/resume", status_code=202)
    def resume(
        run_id: str,
        body: ResumeRequest,
        x_request_id: str = Header(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$"),
    ):
        if body.tenant_id != settings.run_tenant:
            raise HTTPException(403, "服务身份与租户不匹配")
        return app.state.store.submit(x_request_id, body, run_id)

    @app.get("/runs/{run_id}")
    def lookup(run_id: str):
        return app.state.store.read(settings.run_tenant, run_id)

    return app


def run_worker(settings, db, once, poll_seconds):
    require_runtime(settings)
    provider = configured_extraction_provider(settings)
    if provider is None:
        raise ValueError("正式 Worker 缺少模型配置")
    store = RunStore(settings.storage(db)[0], settings.db_options)
    try:
        print("[Worker] IS_MOCK=false · 仅处理 inference_run", flush=True)
        while True:
            processed = store.process_one(settings, provider)
            if once:
                return
            if not processed:
                time.sleep(poll_seconds)
    finally:
        store.engine.dispose()
