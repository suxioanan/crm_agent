from __future__ import annotations

from uuid import uuid4
import json
import logging
import socket
from threading import Event, Lock, Thread
from time import perf_counter

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from lead_agent.crm import CrmOutcomeUnknown, FakeCrmAdapter
from lead_agent.graph import build_discovery_graph
from lead_agent.models import LeadAgentState, TaskStatus
from lead_agent.llm import ModelCallLimitExceeded, ModelOutputInvalid, ModelProvider
from lead_agent.observability import log_event
from lead_agent.providers import CandidateSource, CrmAdapter
from lead_agent.repository import AgentRepository, LeaseLost, TaskCancelled, TaskDeadlineExceeded
from pydantic import ValidationError

CURRENT_SCHEMA_VERSION = 2
worker_logger = logging.getLogger("lead_agent.worker")


class IncompatibleCheckpoint(Exception):
    pass


class AgentService:
    def __init__(
        self,
        repository: AgentRepository,
        checkpointer: BaseCheckpointSaver,
        crm: CrmAdapter | None = None,
        candidate_source: CandidateSource | None = None,
        model_provider: ModelProvider | None = None,
        model_max_calls_per_task: int = 50,
        task_max_execution_seconds: int = 300,
    ) -> None:
        self.repository = repository
        self.crm = crm or FakeCrmAdapter()
        self.task_max_execution_seconds = task_max_execution_seconds
        self._resume_locks: dict[str, Lock] = {}
        self._resume_locks_guard = Lock()
        self.graph = build_discovery_graph(
            repository,
            checkpointer,
            candidate_source,
            model_provider=model_provider,
            max_model_calls_per_task=model_max_calls_per_task,
        )

    def create_task(self, tenant_id: str, target_profile: dict) -> dict:
        task_id = str(uuid4())
        self.repository.create_task(task_id, tenant_id, target_profile, self.task_max_execution_seconds)
        self.repository.set_task_status(task_id, TaskStatus.RUNNING)
        state: LeadAgentState = {
            "task_id": task_id,
            "tenant_id": tenant_id,
            "target_profile": target_profile,
            "status": TaskStatus.RUNNING,
        }
        try:
            self.graph.invoke(
                state,
                config={"configurable": {"thread_id": task_id}},
            )
        except Exception as exc:
            self.repository.set_task_status(task_id, TaskStatus.FAILED, str(exc))
            raise
        return self.repository.get_task(task_id, tenant_id)  # type: ignore[return-value]

    def enqueue_task(
        self,
        tenant_id: str,
        target_profile: dict,
        idempotency_key: str,
        trace_id: str | None = None,
    ) -> tuple[dict, bool]:
        return self.repository.enqueue_task(
            task_id=str(uuid4()),
            tenant_id=tenant_id,
            profile=target_profile,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            max_execution_seconds=self.task_max_execution_seconds,
        )

    def run_next_task(self, worker_id: str | None = None) -> dict | None:
        worker_id = worker_id or f"{socket.gethostname()}-{uuid4()}"
        job = self.repository.claim_next_task(worker_id)
        if job is None:
            return None
        started = perf_counter()
        trace_id = job.get("trace_id") or job["task_id"]
        log_event(
            worker_logger,
            "worker.task.started",
            trace_id=trace_id,
            task_id=job["task_id"],
            attempt=job["attempts"],
        )
        if self.repository.get_task(job["task_id"], job["tenant_id"])["status"] == TaskStatus.CANCEL_REQUESTED:
            self.repository.stop_task_job(job["task_id"], worker_id, TaskStatus.CANCELLED)
            log_event(
                worker_logger,
                "worker.task.cancelled",
                trace_id=trace_id,
                task_id=job["task_id"],
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )
            return {"task_id": job["task_id"], "status": TaskStatus.CANCELLED}
        state: LeadAgentState = {
            "task_id": job["task_id"],
            "tenant_id": job["tenant_id"],
            "target_profile": job["target_profile"],
            "status": TaskStatus.RUNNING,
        }
        stop_heartbeat = Event()

        def renew_lease() -> None:
            while not stop_heartbeat.wait(20):
                if not self.repository.renew_task_lease(job["task_id"], worker_id):
                    return

        heartbeat = Thread(target=renew_lease, daemon=True)
        heartbeat.start()
        try:
            config = {"configurable": {"thread_id": job["task_id"]}}
            if job["attempts"] > 1:
                snapshot = self.graph.get_state(config)
                if snapshot.values:
                    if snapshot.values.get("schema_version") != CURRENT_SCHEMA_VERSION:
                        raise IncompatibleCheckpoint("checkpoint schema version is incompatible")
                    graph_input = None
                else:
                    graph_input = state
            else:
                graph_input = state
            self.graph.invoke(
                graph_input,
                config=config,
            )
        except Exception as exc:
            stop_heartbeat.set()
            heartbeat.join(timeout=1)
            if isinstance(exc, TaskCancelled):
                self.repository.stop_task_job(job["task_id"], worker_id, TaskStatus.CANCELLED)
                outcome = TaskStatus.CANCELLED
            elif isinstance(exc, (ModelCallLimitExceeded, TaskDeadlineExceeded, ModelOutputInvalid, ValidationError, ValueError, IncompatibleCheckpoint)):
                self.repository.stop_task_job(job["task_id"], worker_id, TaskStatus.FAILED, str(exc))
                outcome = TaskStatus.FAILED
            else:
                outcome = self.repository.fail_task_job(job["task_id"], worker_id, str(exc))
            log_event(
                worker_logger,
                "worker.task.failed",
                trace_id=trace_id,
                task_id=job["task_id"],
                outcome=outcome,
                error_type=type(exc).__name__,
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )
            return {"task_id": job["task_id"], "status": outcome, "error": str(exc)}
        stop_heartbeat.set()
        heartbeat.join(timeout=1)
        result = self.repository.get_task(job["task_id"], job["tenant_id"])
        if result["status"] in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED}:
            self.repository.stop_task_job(job["task_id"], worker_id, TaskStatus.CANCELLED)
            result = self.repository.get_task(job["task_id"], job["tenant_id"])
        else:
            self.repository.finish_task_job(job["task_id"], worker_id)
        log_event(
            worker_logger,
            "worker.task.waiting_review"
            if result["status"] == TaskStatus.WAITING_REVIEW
            else "worker.task.completed",
            trace_id=trace_id,
            task_id=job["task_id"],
            status=result["status"],
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )
        return result

    def drain_task_queue(self, worker_id: str | None = None, limit: int = 100) -> list[dict]:
        results = []
        for _ in range(limit):
            result = self.run_next_task(worker_id)
            if result is None:
                break
            results.append(result)
        return results

    def get_task(self, task_id: str, tenant_id: str) -> dict | None:
        return self.repository.get_task(task_id, tenant_id)

    def resume_task(self, task_id: str, tenant_id: str) -> dict:
        task = self.repository.get_task(task_id, tenant_id)
        if task is None:
            raise KeyError("task not found")
        config = {"configurable": {"thread_id": task_id}}
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            raise KeyError("checkpoint not found")
        if snapshot.values.get("schema_version") != CURRENT_SCHEMA_VERSION:
            raise IncompatibleCheckpoint("checkpoint schema version is incompatible")
        if "human_review" in snapshot.next:
            if not self._resume_human_review_if_ready(task_id, tenant_id):
                raise ValueError("task is waiting for terminal review decisions")
            return self.repository.get_task(task_id, tenant_id)  # type: ignore[return-value]
        if task["status"] not in {TaskStatus.RUNNING, TaskStatus.FAILED}:
            raise ValueError(f"task cannot be resumed from {task['status']}")
        self.repository.check_task_active(task_id, tenant_id)
        self.repository.set_task_status(task_id, TaskStatus.RUNNING)
        try:
            self.graph.invoke(None, config=config)
        except Exception as exc:
            self.repository.set_task_status(task_id, TaskStatus.FAILED, str(exc))
            raise
        return self.repository.get_task(task_id, tenant_id)  # type: ignore[return-value]

    def list_review_items(self, task_id: str, tenant_id: str, **filters: object) -> list[dict]:
        return self.repository.list_review_items(task_id, tenant_id, **filters)  # type: ignore[arg-type]

    def submit_review(self, **decision: object) -> dict:
        result = self.repository.submit_review(**decision)  # type: ignore[arg-type]
        self._resume_human_review_if_ready(
            str(decision["item_id"]), str(decision["tenant_id"])
        )
        return result

    def decide_merge_request(self, **decision: object) -> dict:
        return self.repository.decide_merge_request(**decision)  # type: ignore[arg-type]

    def _resume_human_review_if_ready(self, item_id: str, tenant_id: str) -> bool:
        task_id = self.repository.get_review_item_task_id(item_id, tenant_id)
        if task_id is None:
            return False
        with self._resume_locks_guard:
            resume_lock = self._resume_locks.setdefault(task_id, Lock())
        with resume_lock:
            items = self.repository.list_review_items(task_id, tenant_id)
            decided = {"APPROVED", "REJECTED", "NEED_MORE_DATA", "MERGE_DUPLICATE"}
            if not items or any(item["review_status"] not in decided for item in items):
                return False
            config = {"configurable": {"thread_id": task_id}}
            snapshot = self.graph.get_state(config)
            if "human_review" not in snapshot.next:
                return False
            self.graph.invoke(
                Command(resume={"review_complete": True}),
                config=config,
            )
        log_event(
            worker_logger,
            "graph.human_review.resumed",
            task_id=task_id,
            review_item_count=len(items),
        )
        return True

    def process_crm_commands(
        self, item_id: str | None = None, worker_id: str | None = None
    ) -> int:
        worker_id = worker_id or f"{socket.gethostname()}-{uuid4()}"
        processed = 0
        for command in self.repository.pending_crm_commands(item_id):
            command_key = command["idempotency_key"]
            if not self.repository.claim_crm_command(command_key, worker_id):
                continue
            payload = json.loads(command["payload_json"])
            stop_heartbeat = Event()

            def renew_lease() -> None:
                while not stop_heartbeat.wait(20):
                    if not self.repository.renew_crm_lease(command_key, worker_id):
                        return

            heartbeat = Thread(target=renew_lease, daemon=True)
            heartbeat.start()
            try:
                record = self.crm.upsert(
                    idempotency_key=command_key,
                    candidate=payload["candidate"],
                )
            except CrmOutcomeUnknown as exc:
                outcome = (None, str(exc), True)
            except Exception as exc:
                outcome = (None, str(exc), False)
            else:
                outcome = (record.record_id, None, False)
            finally:
                stop_heartbeat.set()
                heartbeat.join(timeout=1)
            try:
                self.repository.complete_crm_command(
                    command_key,
                    worker_id,
                    outcome[0],
                    outcome[1],
                    outcome_unknown=outcome[2],
                )
            except LeaseLost:
                pass
            processed += 1
        return processed

    def drain_crm_commands(
        self, limit: int = 100, worker_id: str | None = None
    ) -> int:
        commands = self.repository.pending_crm_commands()
        processed = 0
        for command in commands[:limit]:
            processed += self.process_crm_commands(
                item_id=command["item_id"], worker_id=worker_id
            )
        return processed

    def cancel_task(self, task_id: str, tenant_id: str) -> bool:
        return self.repository.request_cancel(task_id, tenant_id)
