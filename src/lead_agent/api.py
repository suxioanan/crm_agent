from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Request, status
from pydantic import AfterValidator, BaseModel, Field, model_validator

from lead_agent.agents.lead_discovery.adapters.providers import (
    CandidateSource,
    CrmAdapter,
)
from lead_agent.agents.lead_discovery.schemas import TargetProfile
from lead_agent.database import Database, DatabaseOptions, open_checkpointer
from lead_agent.llm import ModelProvider
from lead_agent.observability import log_event
from lead_agent.repository import (
    DEBUG_PREFIX,
    AgentRepository,
    IdempotencyConflict,
    ReviewConflict,
    TaskDeadlineExceeded,
)
from lead_agent.service import AgentService, IncompatibleCheckpoint
from lead_agent.settings import RuntimeSettings
from lead_agent.workbench import install_workbench

# HTTP 请求日志，按模块名区分接口与后台 Worker 的事件。
logger = logging.getLogger("lead_agent.api")
# 限制外部追踪号的长度和字符集，避免任意文本进入日志。
_TRACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def business_tenant(value: str) -> str:
    if value.startswith(DEBUG_PREFIX):
        raise ValueError("Reserved tenant namespace")
    return value


Tenant = Annotated[str, AfterValidator(business_tenant)]


# 创建任务的请求 DTO。FastAPI 在调用接口前通过 Pydantic 完成反序列化和字段校验。
class CreateTaskRequest(BaseModel):
    # 调用方传入的租户标识，用来限定数据范围，身份鉴权仍需由接入层保证。
    tenant_id: Tenant = Field(min_length=1, max_length=255)
    # 销售提供的目标客户画像，后续搜索和匹配共用这份条件。
    target_profile: TargetProfile
    # 由调用方提供的操作人标识，仅作审计，不能替代身份验证。
    operator_id: str = Field(default="api", min_length=1, max_length=255)


# 单条线索的审核表单，关联字段的约束由下面的跨字段校验器处理。
class ReviewRequest(BaseModel):
    # 审核项所属租户，查询时与审核项 ID 一起使用。
    tenant_id: Tenant = Field(min_length=1, max_length=255)
    # 做出本次决定的审核人，供后续追溯。
    reviewer_id: str = Field(min_length=1)
    # 选择通过、拒绝、补资料或申请合并，决定后续创建哪类记录。
    decision: Literal["approved", "rejected", "need_more_data", "merge_duplicate"]
    # 审核人填写的补充说明，允许省略。
    comment: str | None = None
    # 通过后交给 CRM 的动作，缺省按创建或更新处理。
    crm_action: str | None = None
    # 页面加载时拿到的审核项版本，相当于 Java 乐观锁中的 @Version。
    expected_version: int = Field(ge=0)
    # 补资料时指定要查的字段，每次最多 20 个。
    requested_fields: list[str] = Field(default_factory=list, max_length=20)
    # 重复线索应归入的目标商机 ID，提交申请后还要单独确认。
    merge_target_opportunity_id: str | None = None

    # 相当于类级 Bean Validation。字段解析后检查补查字段、目标商机与审核动作是否匹配。
    @model_validator(mode="after")
    def validate_followup_action(self) -> "ReviewRequest":
        if self.decision == "need_more_data" and not self.requested_fields:
            raise ValueError("requested_fields is required for need_more_data")
        if self.decision != "need_more_data" and self.requested_fields:
            raise ValueError("requested_fields is only valid for need_more_data")
        if self.decision == "merge_duplicate" and not self.merge_target_opportunity_id:
            raise ValueError(
                "merge_target_opportunity_id is required for merge_duplicate"
            )
        if self.decision != "merge_duplicate" and self.merge_target_opportunity_id:
            raise ValueError(
                "merge_target_opportunity_id is only valid for merge_duplicate"
            )
        return self


# 合并申请的二次审批 DTO，独立于首次线索审核。
class MergeRequestDecision(BaseModel):
    # 限定当前可审批的合并申请范围。
    tenant_id: Tenant = Field(min_length=1, max_length=255)
    # 确认或驳回本次合并的人员标识。
    reviewer_id: str = Field(min_length=1)
    # confirm 执行合并，reject 驳回申请。
    decision: Literal["confirm", "reject"]
    # 合并申请本身的版本，防止两人基于同一份旧数据重复审批。
    expected_version: int = Field(ge=0)
    # 对合并决定的补充说明。
    comment: str | None = None


# 应用工厂，类似 Spring 的配置类。组装仓储、外部适配器和路由，测试可传入替代实现。
def create_app(
    db_path: Database | None = None,
    checkpoint_path: Database | None = None,
    *,
    db_options: DatabaseOptions = DatabaseOptions(),
    workbench_tenant: str = "demo-tenant",
    candidate_source: CandidateSource | None = None,
    crm: CrmAdapter | None = None,
    model_provider: ModelProvider | None = None,
    model_max_calls_per_task: int = 50,
    task_max_execution_seconds: int = 300,
) -> FastAPI:
    use_configured_storage = db_path is None and checkpoint_path is None
    settings = RuntimeSettings.from_env(read_storage=use_configured_storage)
    if not settings.is_mock:
        from lead_agent.agents.ppvvcc.adapters.runtime import create_runtime

        if db_path is None and not use_configured_storage:
            raise ValueError("production 需要执行数据库")
        return create_runtime(settings, db_path)
    if use_configured_storage:
        if model_provider is None:
            from lead_agent.llm import configured_extraction_provider

            model_provider = configured_extraction_provider(settings)
            model_max_calls_per_task = settings.model_max_calls_per_task
        db_path, checkpoint_path = settings.storage()
        db_options = settings.db_options
        workbench_tenant = settings.workbench_tenant
    if db_path is None or checkpoint_path is None:
        raise ValueError("Specify both database and checkpoint or neither")
    repository = AgentRepository(db_path, db_options)

    # 类似 Bean 的初始化和销毁回调。yield 前准备服务，应用退出时释放检查点连接。
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with open_checkpointer(
            checkpoint_path, repository.engine, db_options.auto_init
        ) as checkpointer:
            # 应用级共享服务，接口通过 request.app.state 访问同一实例。
            app.state.agent = AgentService(
                repository,
                checkpointer,
                crm=crm,
                candidate_source=candidate_source,
                model_provider=model_provider,
                model_max_calls_per_task=model_max_calls_per_task,
                task_max_execution_seconds=task_max_execution_seconds,
            )
            try:
                yield
            finally:
                repository.engine.dispose()

    app = FastAPI(title="Lead Agent PoC", version="0.1.0", lifespan=lifespan)

    # 类似 Servlet Filter。围绕请求处理记录追踪号、耗时与响应状态。
    @app.middleware("http")
    async def request_observability(request: Request, call_next):
        incoming = request.headers.get("X-Trace-Id", "")
        trace_id = incoming if _TRACE_ID_PATTERN.fullmatch(incoming) else str(uuid4())
        # 当前请求专属的追踪号，供下游处理和日志关联使用。
        request.state.trace_id = trace_id
        started = perf_counter()
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        log_event(
            logger,
            "api.request.completed",
            trace_id=trace_id,
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )
        return response

    # 存活探针，返回进程响应状态，未检查外部 CRM 或模型连通性。
    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "debug", "is_mock": True}

    # 接收任务并入队，HTTP 202 表示已受理。相同幂等键对应不同请求时返回 409。
    @app.post("/internal/lead-agent/tasks", status_code=status.HTTP_202_ACCEPTED)
    def create_task(
        body: CreateTaskRequest,
        request: Request,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1),
    ) -> dict:
        try:
            task, created = request.app.state.agent.enqueue_task(
                body.tenant_id,
                body.target_profile.model_dump(mode="json"),
                idempotency_key,
                request.state.trace_id,
                operator_id=body.operator_id,
            )
        except IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "task_id": task["task_id"],
            "status": task["status"],
            "created": created,
        }

    # 按租户和任务 ID 查看进度，当前租户查不到时返回 404。
    @app.get("/internal/lead-agent/tasks/{task_id}")
    def get_task(
        task_id: str,
        request: Request,
        tenant_id: Annotated[str, Query(min_length=1), AfterValidator(business_tenant)],
    ) -> dict:
        task = request.app.state.agent.get_task(task_id, tenant_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return task

    # 校验分数上下限，再把查询条件交给服务层筛选本任务的审核项。
    @app.get("/internal/lead-agent/tasks/{task_id}/review-items")
    def list_review_items(
        task_id: str,
        request: Request,
        tenant_id: Annotated[str, Query(min_length=1), AfterValidator(business_tenant)],
        min_score: int | None = Query(default=None, ge=0, le=100),
        max_score: int | None = Query(default=None, ge=0, le=100),
        industry: str | None = Query(default=None, min_length=1),
        region: str | None = Query(default=None, min_length=1),
        review_status: str | None = Query(
            default=None,
            alias="status",
            pattern="^(PENDING|APPROVED|REJECTED|NEED_MORE_DATA|MERGE_DUPLICATE|MERGED|MERGE_REJECTED)$",
        ),
        risk_flag: str | None = Query(default=None, min_length=1),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> list[dict]:
        if request.app.state.agent.get_task(task_id, tenant_id) is None:
            raise HTTPException(status_code=404, detail="task not found")
        if min_score is not None and max_score is not None and min_score > max_score:
            raise HTTPException(
                status_code=422, detail="min_score must be <= max_score"
            )
        return request.app.state.agent.list_review_items(
            task_id,
            tenant_id,
            min_score=min_score,
            max_score=max_score,
            industry=industry,
            region=region,
            status=review_status,
            risk_flag=risk_flag,
            limit=limit,
            offset=offset,
        )

    # 提交取消请求并返回最新任务状态，执行中的任务可能仍处于取消请求阶段。
    @app.post("/internal/lead-agent/tasks/{task_id}/cancel")
    def cancel_task(
        task_id: str,
        request: Request,
        tenant_id: Annotated[str, Query(min_length=1), AfterValidator(business_tenant)],
    ) -> dict:
        if not request.app.state.agent.cancel_task(task_id, tenant_id):
            raise HTTPException(status_code=404, detail="task not found")
        return request.app.state.agent.get_task(task_id, tenant_id)

    # 请求服务从检查点继续执行，缺少记录返回 404，状态冲突返回 409。
    @app.post("/internal/lead-agent/tasks/{task_id}/resume")
    def resume_task(
        task_id: str,
        request: Request,
        tenant_id: Annotated[str, Query(min_length=1), AfterValidator(business_tenant)],
    ) -> dict:
        try:
            return request.app.state.agent.resume_task(task_id, tenant_id, defer=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except IncompatibleCheckpoint as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ValueError, TaskDeadlineExceeded, ReviewConflict) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 将审核表单和幂等键传给服务层，过期版本或冲突的重复请求返回 409。
    @app.post("/internal/lead-agent/review-items/{item_id}/decision")
    def submit_review(
        item_id: str,
        body: ReviewRequest,
        request: Request,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1),
    ) -> dict:
        try:
            return request.app.state.agent.submit_review(
                defer_resume=True,
                item_id=item_id,
                tenant_id=body.tenant_id,
                reviewer_id=body.reviewer_id,
                decision=body.decision,
                comment=body.comment,
                expected_version=body.expected_version,
                idempotency_key=idempotency_key,
                crm_action=body.crm_action,
                requested_fields=body.requested_fields,
                merge_target_opportunity_id=body.merge_target_opportunity_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ReviewConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 处理合并申请的最终决定，将找不到申请和审批冲突映射为 HTTP 错误。
    @app.post("/internal/lead-agent/merge-requests/{merge_request_id}/decision")
    def decide_merge_request(
        merge_request_id: str,
        body: MergeRequestDecision,
        request: Request,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1),
    ) -> dict:
        try:
            return request.app.state.agent.decide_merge_request(
                merge_request_id=merge_request_id,
                tenant_id=body.tenant_id,
                reviewer_id=body.reviewer_id,
                decision=body.decision,
                comment=body.comment,
                expected_version=body.expected_version,
                idempotency_key=idempotency_key,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ReviewConflict, IdempotencyConflict) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    install_workbench(app, workbench_tenant)
    return app
