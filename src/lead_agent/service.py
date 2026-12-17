from __future__ import annotations

import json
import logging
import socket
from collections.abc import Callable
from threading import Event, Lock, Thread
from time import perf_counter, sleep
from uuid import uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from pydantic import ValidationError

from lead_agent.agent_registry import discover
from lead_agent.agents.lead_discovery.adapters.crm import (
    CrmOutcomeUnknown,
    FakeCrmAdapter,
)
from lead_agent.agents.lead_discovery.adapters.providers import (
    CandidateSource,
    CrmAdapter,
)
from lead_agent.agents.lead_discovery.agent import (
    CURRENT_SCHEMA_VERSION,
    GRAPH_REGISTRY,
)
from lead_agent.agents.lead_discovery.graph import (
    build_discovery_graph as build_discovery_graph,
)
from lead_agent.agents.lead_discovery.schemas import LeadAgentState, TaskStatus
from lead_agent.agents.lead_discovery.workflows import snapshot
from lead_agent.llm import ModelCallLimitExceeded, ModelOutputInvalid, ModelProvider
from lead_agent.observability import log_event
from lead_agent.repository import (
    DEBUG_PREFIX,
    AgentRepository,
    LeaseLost,
    TaskCancelled,
    TaskDeadlineExceeded,
    task_lease,
)
from lead_agent.runs import RunObserver

# 记录后台执行、恢复和任务处理事件的日志对象。
worker_logger = logging.getLogger("lead_agent.worker")


# 已保存状态与当前代码结构不兼容，阻止按错误字段继续执行。
class IncompatibleCheckpoint(Exception):
    pass


# 业务服务层，类似 Spring @Service。协调仓储、编译后的图、人工审核和 CRM 写入。
class AgentService:
    # 通过构造参数注入依赖，同一服务实例可用不同任务 ID 执行同一张图。
    def __init__(
        self,
        repository: AgentRepository,
        checkpointer: BaseCheckpointSaver,
        crm: CrmAdapter | None = None,
        candidate_source: CandidateSource | None = None,
        model_provider: ModelProvider | None = None,
        model_max_calls_per_task: int = 50,
        task_max_execution_seconds: int = 300,
        observe: Callable | None = None,
    ) -> None:
        # 任务、审核和 CRM 命令共用的数据访问对象。
        self.repository = repository
        self.debug_agents = discover()
        # CRM 写入适配器，未注入时使用内存模拟实现。
        self.crm = crm or FakeCrmAdapter()
        # 单个任务的执行时限，以秒为单位，覆盖多个节点。
        self.task_max_execution_seconds = task_max_execution_seconds
        # 按任务 ID 存放的进程内互斥锁，避免同一服务实例同时恢复同一任务。
        self._resume_locks: dict[str, Lock] = {}
        # 保护上方锁表的创建和读取，具体恢复操作使用各任务自己的锁。
        self._resume_locks_guard = Lock()
        self.debug_crm = FakeCrmAdapter()
        self.model_provider = model_provider
        self.observer = RunObserver(repository, model_provider)
        self.graphs = {}
        for code, factory in GRAPH_REGISTRY.items():
            self.graphs[code] = factory(
                repository,
                checkpointer,
                candidate_source,
                model_provider=model_provider,
                max_model_calls_per_task=model_max_calls_per_task,
                observe=observe or self.observer.observe,
            )
        self.graph = self.graphs["lead_discovery"]
        self._candidate_source = candidate_source
        self._saver = checkpointer
        self._model_limit = model_max_calls_per_task

    # 使用独立样本数据源和模拟 CRM，调试请求不能继承生产数据源。
    def graph_for(self, job):
        code = job["agent_code"]
        if code not in GRAPH_REGISTRY:
            raise ValueError("Unknown agent")
        debug = job["execution_mode"] == "debug"
        if job["execution_mode"] not in ("production", "debug") or debug != job[
            "tenant_id"
        ].startswith(DEBUG_PREFIX):
            raise ValueError("Invalid execution namespace")
        version, flow = snapshot(self.repository, job["task_id"])
        if not debug and version == 1:
            return self.graphs[code]
        wants_model = flow.model_policy == "configured" and (
            not debug or job["use_model"]
        )
        provider = self.model_provider if wants_model else None
        if debug and wants_model and not provider:
            raise ValueError("Worker has no model configured")
        return GRAPH_REGISTRY[code](
            self.repository,
            self._saver,
            candidate_source=None if debug else self._candidate_source,
            model_provider=provider,
            max_model_calls_per_task=self._model_limit,
            workflow=flow,
            observe=RunObserver(self.repository, provider, flow).observe,
        )

    # 同步入口，建任务后立即执行到暂停或结束。异常时保存失败原因并向调用方抛出。
    def create_task(self, tenant_id: str, target_profile: dict) -> dict:
        task_id = str(uuid4())
        self.repository.create_task(
            task_id, tenant_id, target_profile, self.task_max_execution_seconds
        )
        self.repository.set_task_status(task_id, TaskStatus.RUNNING)
        state: LeadAgentState = {
            "task_id": task_id,
            "tenant_id": tenant_id,
            "target_profile": target_profile,
            "status": TaskStatus.RUNNING,
        }
        try:
            self.graph_for(
                dict(
                    task_id=task_id,
                    tenant_id=tenant_id,
                    agent_code="lead_discovery",
                    execution_mode="production",
                )
            ).invoke(
                state,
                config={"configurable": {"thread_id": task_id}},
            )
        except Exception as exc:
            self.repository.set_task_status(task_id, TaskStatus.FAILED, str(exc))
            raise
        return self.repository.get_task(task_id, tenant_id)  # type: ignore[return-value]

    # 异步入口，保存任务和幂等信息后返回，由独立 Worker 领取执行。
    def enqueue_task(
        self,
        tenant_id: str,
        target_profile: dict,
        idempotency_key: str,
        trace_id: str | None = None,
        *,
        debug_owner=None,
        use_model=True,
        operator_id="api",
        preview=None,
        expected_workflow=None,
    ) -> tuple[dict, bool]:
        return self.repository.enqueue_task(
            task_id=str(uuid4()),
            tenant_id=tenant_id,
            profile=target_profile,
            idempotency_key=idempotency_key,
            trace_id=trace_id or str(uuid4()),
            debug_owner=debug_owner,
            use_model=use_model,
            operator_id=operator_id,
            preview=preview,
            expected_workflow=expected_workflow,
            max_execution_seconds=self.task_max_execution_seconds,
        )

    # 尝试领取一个作业，启动租约心跳并按检查点决定从头执行或续跑，空队列返回 None。
    def run_next_task(self, worker_id: str | None = None) -> dict | None:
        worker_id = f"{(worker_id or socket.gethostname())[:180]}-{uuid4()}"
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
        if (
            self.repository.get_task(job["task_id"], job["tenant_id"])["status"]
            == TaskStatus.CANCEL_REQUESTED
        ):
            self.repository.stop_task_job(
                job["task_id"], worker_id, TaskStatus.CANCELLED
            )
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

        # 后台心跳定期延长任务处理权，收到停止信号或失去租约后退出。
        def renew_lease() -> None:
            while not stop_heartbeat.wait(20):
                if not self.repository.renew_task_lease(job["task_id"], worker_id):
                    return

        heartbeat = Thread(target=renew_lease, daemon=True)
        heartbeat.start()
        try:
            # 这里的 thread_id 是持久化进度的业务键，与 Java 线程 ID 无关。
            config = {"configurable": {"thread_id": job["task_id"]}}
            graph = self.graph_for(job)
            if job["resume_kind"]:
                snapshot = graph.get_state(config)
                if (
                    not snapshot.values
                    or snapshot.values.get("schema_version") != CURRENT_SCHEMA_VERSION
                ):
                    raise IncompatibleCheckpoint(
                        "Checkpoint unavailable or incompatible"
                    )
                graph_input = (
                    Command(resume={"review_complete": True})
                    if "human_review" in snapshot.next
                    else None
                )
            elif job["attempts"] > 1:
                snapshot = graph.get_state(config)
                if snapshot.values:
                    if snapshot.values.get("schema_version") != CURRENT_SCHEMA_VERSION:
                        raise IncompatibleCheckpoint(
                            "checkpoint schema version is incompatible"
                        )
                    graph_input = None
                else:
                    graph_input = state
            else:
                graph_input = state
            with task_lease(job["task_id"], worker_id):
                graph.invoke(graph_input, config=config)
        except Exception as exc:
            stop_heartbeat.set()
            heartbeat.join(timeout=1)
            if isinstance(exc, TaskCancelled):
                self.repository.stop_task_job(
                    job["task_id"], worker_id, TaskStatus.CANCELLED
                )
                outcome = TaskStatus.CANCELLED
            elif isinstance(
                exc,
                (
                    ModelCallLimitExceeded,
                    TaskDeadlineExceeded,
                    ModelOutputInvalid,
                    ValidationError,
                    ValueError,
                    IncompatibleCheckpoint,
                ),
            ):
                self.repository.stop_task_job(
                    job["task_id"], worker_id, TaskStatus.FAILED, str(exc)
                )
                outcome = TaskStatus.FAILED
            else:
                outcome = self.repository.fail_task_job(
                    job["task_id"], worker_id, str(exc)
                )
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
            self.repository.stop_task_job(
                job["task_id"], worker_id, TaskStatus.CANCELLED
            )
            result = self.repository.get_task(job["task_id"], job["tenant_id"])
        else:
            self.repository.finish_task_job(job["task_id"], worker_id)
            result = self.repository.get_task(job["task_id"], job["tenant_id"])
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

    # 循环取任务直到没有可领取的作业或达到本轮上限，收集各次处理结果。
    def drain_task_queue(
        self, worker_id: str | None = None, limit: int = 100
    ) -> list[dict]:
        results = []
        for _ in range(limit):
            result = self.run_next_task(worker_id)
            if result is None:
                break
            results.append(result)
        return results

    # 按租户查询业务任务，未找到时向上层返回 None。
    def get_task(self, task_id: str, tenant_id: str) -> dict | None:
        return self.repository.get_task(task_id, tenant_id)

    def _saved_graph(self, task_id, tenant_id):
        """恢复任务时，沿用入队时的定义、数据源和模型开关。"""
        with self.repository.connect() as db:
            row = db.execute(
                "SELECT agent_code,execution_mode,use_model FROM agent_run WHERE task_id=?",
                (task_id,),
            ).first()
        if not row:
            return self.graph
        return self.graph_for(
            dict(
                task_id=task_id,
                tenant_id=tenant_id,
                agent_code=row["agent_code"],
                execution_mode=row["execution_mode"],
                use_model=row["use_model"],
            )
        )

    # 核对检查点版本与待执行节点，人工暂停走审核放行逻辑，其他可恢复状态从断点继续。
    def resume_task(self, task_id: str, tenant_id: str, *, defer=False) -> dict:
        task = self.repository.get_task(task_id, tenant_id)
        if task is None:
            raise KeyError("task not found")
        config = {"configurable": {"thread_id": task_id}}
        graph = self._saved_graph(task_id, tenant_id)
        snapshot = graph.get_state(config)
        if not snapshot.values:
            raise KeyError("checkpoint not found")
        if snapshot.values.get("schema_version") != CURRENT_SCHEMA_VERSION:
            raise IncompatibleCheckpoint("checkpoint schema version is incompatible")
        if defer:
            human = "human_review" in snapshot.next
            if human:
                items = self.list_review_items(task_id, tenant_id)
                if not items or any(i["review_status"] == "PENDING" for i in items):
                    raise ValueError("task is waiting for terminal review decisions")
            elif (
                task["status"] not in {TaskStatus.RUNNING, TaskStatus.FAILED}
                or not snapshot.next
            ):
                raise ValueError("task not resumable")
            self.repository.queue_resume(
                task_id, tenant_id, "review" if human else "retry"
            )
            return self.repository.get_task(task_id, tenant_id)
        if "human_review" in snapshot.next:
            if not self._resume_human_review_if_ready(task_id, tenant_id):
                raise ValueError("task is waiting for terminal review decisions")
            return self.repository.get_task(task_id, tenant_id)  # type: ignore[return-value]
        if task["status"] not in {TaskStatus.RUNNING, TaskStatus.FAILED}:
            raise ValueError(f"task cannot be resumed from {task['status']}")
        self.repository.check_task_active(task_id, tenant_id)
        self.repository.set_task_status(task_id, TaskStatus.RUNNING)
        try:
            # None 表示使用检查点中的状态继续执行，无须重新提交原始画像。
            graph.invoke(None, config=config)
        except Exception as exc:
            self.repository.set_task_status(task_id, TaskStatus.FAILED, str(exc))
            raise
        return self.repository.get_task(task_id, tenant_id)  # type: ignore[return-value]

    # 转发审核查询条件，**filters 类似把命名参数收集为 Map 再展开传递。
    def list_review_items(
        self, task_id: str, tenant_id: str, **filters: object
    ) -> list[dict]:
        return self.repository.list_review_items(task_id, tenant_id, **filters)  # type: ignore[arg-type]

    # 先提交单条审核决定，再尝试恢复所属工作流。其余条目尚未决定时继续等待。
    def submit_review(self, **decision: object) -> dict:
        result = self.repository.submit_review(**decision)  # type: ignore[arg-type]
        if decision.get("defer_resume"):
            return result
        tenant_id = str(decision["tenant_id"])
        task_id = self.repository.get_review_item_task_id(
            str(decision["item_id"]), tenant_id
        )
        if task_id is not None:
            self._resume_human_review_if_ready(task_id, tenant_id)
        return result

    # 将合并申请的二次审批交给仓储，在一个事务中更新关联记录。
    def decide_merge_request(self, **decision: object) -> dict:
        return self.repository.decide_merge_request(**decision)  # type: ignore[arg-type]

    # 手动恢复和自动恢复统一传任务 ID，在任务锁内核对全部决定和当前暂停节点，符合条件时发送恢复命令。
    def _resume_human_review_if_ready(self, task_id: str, tenant_id: str) -> bool:
        with self._resume_locks_guard:
            resume_lock = self._resume_locks.setdefault(task_id, Lock())
        with resume_lock:
            items = self.repository.list_review_items(task_id, tenant_id)
            decided = {"APPROVED", "REJECTED", "NEED_MORE_DATA", "MERGE_DUPLICATE"}
            if not items or any(item["review_status"] not in decided for item in items):
                return False
            config = {"configurable": {"thread_id": task_id}}
            graph = self._saved_graph(task_id, tenant_id)
            snapshot = graph.get_state(config)
            if "human_review" not in snapshot.next:
                return False
            graph.invoke(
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

    # 逐条领取并执行 CRM 命令，区分明确失败与远端结果未知，丢失租约时放弃写回。
    def _dispatch_crm(self, command, worker_id, *, automatic=False):
        key = command["idempotency_key"]
        owner = f"{(worker_id or socket.gethostname())[:180]}-{uuid4()}"
        if not self.repository.claim_crm_command(key, owner, automatic=automatic):
            return False
        stop = Event()

        def renew():
            while not stop.wait(20):
                try:
                    if not self.repository.renew_crm_lease(key, owner):
                        return
                except Exception:
                    worker_logger.warning("CRM 续租失败")

        heartbeat = Thread(target=renew, daemon=True)
        heartbeat.start()
        try:
            current = self.repository.get_crm_command(key)
            if not current or current["lease_owner"] != owner:
                return False
            receipt = current["crm_record_id"]
            staged = bool(receipt)
            error = None
            unknown = False
            if not staged:
                adapter = (
                    self.debug_crm if command["execution_mode"] == "debug" else self.crm
                )
                try:
                    payload = json.loads(current["payload_json"])
                    result = adapter.upsert(
                        idempotency_key=key, candidate=payload["candidate"]
                    )
                    receipt = getattr(result, "record_id", None)
                    if not isinstance(receipt, str) or not receipt.strip():
                        receipt = None
                        raise CrmOutcomeUnknown("Missing remote receipt")
                except (CrmOutcomeUnknown, TimeoutError, ConnectionError) as exc:
                    unknown = True
                    error = type(exc).__name__
                except Exception as exc:
                    error = type(exc).__name__
            # 这里只重试本地持久化，不在循环中调用外部接口。
            for attempt in range(3):
                try:
                    if receipt and not staged:
                        self.repository.stage_crm_receipt(key, owner, receipt)
                        staged = True
                    self.repository.complete_crm_command(
                        key, owner, receipt, error, outcome_unknown=unknown
                    )
                    break
                except LeaseLost:
                    break
                except Exception:
                    if attempt < 2:
                        sleep(0.05 * (attempt + 1))
                        continue
                    worker_logger.exception("CRM 本地回写失败，保留原幂等键等待恢复")
                    try:
                        self.repository.defer_crm_completion(key, owner)
                    except Exception:
                        worker_logger.exception("CRM 本地状态无法写入，等待租约到期")
            return True
        finally:
            stop.set()
            heartbeat.join(timeout=1)

    def process_crm_commands(
        self, item_id: str | None = None, worker_id: str | None = None
    ) -> int:
        return sum(
            self._dispatch_crm(c, worker_id)
            for c in self.repository.pending_crm_commands(item_id)
        )

    def drain_crm_commands(self, limit: int = 100, worker_id: str | None = None) -> int:
        commands = self.repository.pending_crm_commands(limit=limit, automatic=True)
        return sum(self._dispatch_crm(c, worker_id, automatic=True) for c in commands)

    # 按租户提交取消请求，返回仓储受理结果。
    def cancel_task(self, task_id: str, tenant_id: str) -> bool:
        return self.repository.request_cancel(task_id, tenant_id)
