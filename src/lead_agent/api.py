from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path
import re
from time import perf_counter
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, model_validator
from langgraph.checkpoint.sqlite import SqliteSaver

from lead_agent.models import TargetProfile
from lead_agent.llm import ModelProvider
from lead_agent.observability import log_event
from lead_agent.providers import CandidateSource, CrmAdapter
from lead_agent.repository import (
    AgentRepository,
    IdempotencyConflict,
    ReviewConflict,
    TaskDeadlineExceeded,
)
from lead_agent.service import AgentService
from lead_agent.service import IncompatibleCheckpoint

logger = logging.getLogger("lead_agent.api")
_TRACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class CreateTaskRequest(BaseModel):
    tenant_id: str = Field(min_length=1)
    target_profile: TargetProfile


class ReviewRequest(BaseModel):
    tenant_id: str = Field(min_length=1)
    reviewer_id: str = Field(min_length=1)
    decision: Literal["approved", "rejected", "need_more_data", "merge_duplicate"]
    comment: str | None = None
    crm_action: str | None = None
    expected_version: int = Field(ge=0)
    requested_fields: list[str] = Field(default_factory=list, max_length=20)
    merge_target_opportunity_id: str | None = None

    @model_validator(mode="after")
    def validate_followup_action(self) -> "ReviewRequest":
        if self.decision == "need_more_data" and not self.requested_fields:
            raise ValueError("requested_fields is required for need_more_data")
        if self.decision != "need_more_data" and self.requested_fields:
            raise ValueError("requested_fields is only valid for need_more_data")
        if self.decision == "merge_duplicate" and not self.merge_target_opportunity_id:
            raise ValueError("merge_target_opportunity_id is required for merge_duplicate")
        if self.decision != "merge_duplicate" and self.merge_target_opportunity_id:
            raise ValueError("merge_target_opportunity_id is only valid for merge_duplicate")
        return self


class MergeRequestDecision(BaseModel):
    tenant_id: str = Field(min_length=1)
    reviewer_id: str = Field(min_length=1)
    decision: Literal["confirm", "reject"]
    expected_version: int = Field(ge=0)
    comment: str | None = None


def create_app(
    db_path: str | Path,
    checkpoint_path: str | Path,
    *,
    candidate_source: CandidateSource | None = None,
    crm: CrmAdapter | None = None,
    model_provider: ModelProvider | None = None,
    model_max_calls_per_task: int = 50,
    task_max_execution_seconds: int = 300,
) -> FastAPI:
    db_path = Path(db_path)
    checkpoint_path = Path(checkpoint_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    repository = AgentRepository(db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer:
            app.state.agent = AgentService(
                repository,
                checkpointer,
                crm=crm,
                candidate_source=candidate_source,
                model_provider=model_provider,
                model_max_calls_per_task=model_max_calls_per_task,
                task_max_execution_seconds=task_max_execution_seconds,
            )
            yield

    app = FastAPI(title="Lead Agent PoC", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def request_observability(request: Request, call_next):
        incoming = request.headers.get("X-Trace-Id", "")
        trace_id = incoming if _TRACE_ID_PATTERN.fullmatch(incoming) else str(uuid4())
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

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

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

    @app.get("/internal/lead-agent/tasks/{task_id}")
    def get_task(
        task_id: str,
        request: Request,
        tenant_id: str = Query(min_length=1),
    ) -> dict:
        task = request.app.state.agent.get_task(task_id, tenant_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return task

    @app.get("/internal/lead-agent/tasks/{task_id}/review-items")
    def list_review_items(
        task_id: str,
        request: Request,
        tenant_id: str = Query(min_length=1),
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
            raise HTTPException(status_code=422, detail="min_score must be <= max_score")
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

    @app.post("/internal/lead-agent/tasks/{task_id}/cancel")
    def cancel_task(
        task_id: str,
        request: Request,
        tenant_id: str = Query(min_length=1),
    ) -> dict:
        if not request.app.state.agent.cancel_task(task_id, tenant_id):
            raise HTTPException(status_code=404, detail="task not found")
        return request.app.state.agent.get_task(task_id, tenant_id)

    @app.post("/internal/lead-agent/tasks/{task_id}/resume")
    def resume_task(
        task_id: str,
        request: Request,
        tenant_id: str = Query(min_length=1),
    ) -> dict:
        try:
            return request.app.state.agent.resume_task(task_id, tenant_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except IncompatibleCheckpoint as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ValueError, TaskDeadlineExceeded) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/internal/lead-agent/review-items/{item_id}/decision")
    def submit_review(
        item_id: str,
        body: ReviewRequest,
        request: Request,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1),
    ) -> dict:
        try:
            return request.app.state.agent.submit_review(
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

    return app
