from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Iterator
from uuid import uuid4

from sqlalchemy.engine import RowMapping

from lead_agent.agents.lead_discovery.schemas import (
    LeadCandidate,
    ReviewDecision,
    TargetProfile,
    TaskStatus,
)
from lead_agent.agents.lead_discovery.workflows import bind
from lead_agent.database import (
    Database,
    DatabaseOptions,
    Session,
    business_engine,
    initialize_schema,
)
from lead_agent.runs import append_event


# 任务已收到取消指令，通知上层停止后续节点。
class TaskCancelled(Exception):
    pass


# 超过任务级截止时间，继续重试也无法延长该期限。
class TaskDeadlineExceeded(Exception):
    pass


# 当前审核状态或版本不允许此次操作，调用方应刷新记录。
class ReviewConflict(Exception):
    pass


# 相同幂等键携带了不同的请求内容，拒绝复用旧结果。
class IdempotencyConflict(Exception):
    pass


# 当前 Worker 已失去处理权，禁止旧回执覆盖新持有者的结果。
class LeaseLost(Exception):
    pass


# LangGraph 会传播当前任务上下文。过期或被接管的 Worker 不得再写业务结果。
_current_job = ContextVar("current_lead_job", default=None)


@contextmanager
def task_lease(task_id, owner):
    token = _current_job.set((task_id, owner))
    try:
        yield
    finally:
        _current_job.reset(token)


def require_lease(db, task_id):
    current = _current_job.get()
    if not current or current[0] != task_id:
        return
    row = db.execute(
        """SELECT 1 FROM task_queue WHERE task_id=? AND status='PROCESSING'
             AND lease_owner=? AND lease_until>?""",
        (task_id, current[1], datetime.now(timezone.utc).isoformat()),
    ).first()
    if not row:
        raise LeaseLost("Task lease expired or reassigned")


# 按键名排序后序列化，消除字典插入顺序对请求摘要的影响。
def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# 对稳定的 JSON 文本计算 SHA-256，用于比较两次请求的内容。
def _hash(value: object) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


# 驱动返回的时间对象转为与 SQLite 一致的 UTC 文本，保证 HTTP、CLI 及日志可以直接序列化。
def _record(row: RowMapping) -> dict:
    return {
        key: value.isoformat(sep=" ") if isinstance(value, datetime) else value
        for key, value in row.items()
    }


# 调试任务使用独立业务命名空间，展示权限仍按所属租户检查。
DEBUG_PREFIX = "__workbench__:"


# 与任务创建共用事务，Worker 不会读到缺少执行策略的任务。
def register_run(
    db,
    task_id,
    tenant_id,
    *,
    mode="production",
    source="api",
    operator="api",
    use_model=True,
    preview=None,
    expected_workflow=None,
):
    db.execute(
        """INSERT INTO agent_run(task_id,tenant_id,agent_code,execution_mode,
                  trigger_source,operator_id,use_model,started_at)
                  VALUES (?, ?, 'lead_discovery', ?, ?, ?, ?, ?)""",
        (
            task_id,
            tenant_id,
            mode,
            source,
            operator,
            int(use_model),
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    bind(db, task_id, tenant_id, preview, expected_workflow)


# 统一业务仓储，SQLite、MySQL 和 PostgreSQL 使用同一套任务及审核规则。
class AgentRepository:
    # 组装连接池并准备业务表。
    def __init__(self, path: Database, options: DatabaseOptions = DatabaseOptions()):
        # 每个服务实例共享连接池，每个事务单独领取连接。
        self.options = options
        self.engine = business_engine(path, options)
        self.initialize()

    # 类似 @Transactional，正常退出自动提交，抛出异常自动回滚。
    @contextmanager
    def connect(self) -> Iterator[Session]:
        with self.engine.begin() as connection:
            yield Session(connection)

    # 根据启动策略应用迁移或仅验证已有结构。
    def initialize(self) -> None:
        initialize_schema(self.engine, auto_init=self.options.auto_init)

    # 在请求模型前检查并占用一次调用额度，返回 False 表示额度不足。
    def start_model_call(self, task_id: str, max_calls: int) -> bool:
        with self.connect() as db:
            db.lock_writes()
            require_lease(db, task_id)
            row = db.execute(
                "SELECT model_call_count, status, deadline_at FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._check_active(row)
            if row["model_call_count"] >= max_calls:
                return False
            db.execute(
                """UPDATE tasks SET model_call_count = model_call_count + 1,
                   updated_at = CURRENT_TIMESTAMP WHERE task_id = ?""",
                (task_id,),
            )
            return True

    # 检查任务行中的取消状态和截止时间，分别抛出对应的业务异常。
    @staticmethod
    def _check_active(row: RowMapping) -> None:
        if row["status"] in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED}:
            raise TaskCancelled("task cancellation requested")
        if row["deadline_at"] and datetime.fromisoformat(
            row["deadline_at"]
        ) <= datetime.now(timezone.utc):
            raise TaskDeadlineExceeded("task execution deadline exceeded")

    # 按任务和租户查询再检查可执行性，找不到任务时抛出 KeyError。
    def check_task_active(self, task_id: str, tenant_id: str) -> None:
        with self.connect() as db:
            require_lease(db, task_id)
            row = db.execute(
                "SELECT status, deadline_at FROM tasks WHERE task_id = ? AND tenant_id = ?",
                (task_id, tenant_id),
            ).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._check_active(row)

    # 按任务和企业键查找已抽取事实，若重试时来源摘要发生变化则拒绝复用。
    def get_extraction_result(
        self, task_id: str, candidate_key: str, source_hash: str
    ) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT source_hash, facts_json FROM extraction_results WHERE task_id = ? AND candidate_key = ?",
                (task_id, candidate_key),
            ).fetchone()
            if row is None:
                return None
            if row["source_hash"] != source_hash:
                raise ValueError("candidate source changed during task retry")
            return json.loads(row["facts_json"])

    # 持久化已成功抽取的事实及来源摘要，供同一任务重试时跳过模型调用。
    def save_extraction_result(
        self, task_id: str, candidate_key: str, source_hash: str, facts: dict
    ) -> None:
        with self.connect() as db:
            db.lock_writes()
            require_lease(db, task_id)
            db.insert_once(
                """INSERT INTO extraction_results(task_id, candidate_key, source_hash, facts_json)
                   VALUES (?, ?, ?, ?)""",
                (task_id, candidate_key, source_hash, _json(facts)),
                "task_id",
            )

    # 汇总本次模型调用的耗时、令牌用量及失败情况，区分用量未知和零消耗。
    def finish_model_call(
        self,
        task_id: str,
        *,
        input_tokens: int | None,
        output_tokens: int | None,
        duration_ms: float,
        failed: bool = False,
    ) -> None:
        unknown = input_tokens is None or output_tokens is None
        with self.connect() as db:
            require_lease(db, task_id)
            db.execute(
                """UPDATE tasks SET
                       model_failed_calls = model_failed_calls + ?,
                       model_input_tokens = model_input_tokens + ?,
                       model_output_tokens = model_output_tokens + ?,
                       model_usage_unknown_calls = model_usage_unknown_calls + ?,
                       model_duration_ms = model_duration_ms + ?,
                       updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ?""",
                (
                    int(failed),
                    input_tokens or 0,
                    output_tokens or 0,
                    int(unknown),
                    duration_ms,
                    task_id,
                ),
            )

    # 在同一事务中处理幂等校验、任务和队列记录，返回任务及是否首次创建的标志。
    def enqueue_task(
        self,
        *,
        task_id: str,
        tenant_id: str,
        profile: dict,
        idempotency_key: str,
        trace_id: str | None = None,
        max_execution_seconds: int = 300,
        debug_owner: str | None = None,
        use_model: bool = True,
        operator_id: str = "api",
        preview=None,
        expected_workflow=None,
    ) -> tuple[dict, bool]:
        if preview is not None and not debug_owner:
            raise ValueError("Draft execution requires debug mode")
        if bool(debug_owner) != tenant_id.startswith(DEBUG_PREFIX):
            raise ValueError("Invalid tenant namespace")
        request_data = {"tenant_id": tenant_id, "profile": profile}
        if debug_owner:
            request_data.update(
                owner=debug_owner,
                model=use_model,
                version=expected_workflow,
                preview=preview.model_dump() if preview else None,
            )
        request_hash = _hash(request_data)
        with self.connect() as db:
            db.lock_writes()
            existing = db.execute(
                "SELECT request_hash, task_id FROM task_requests WHERE tenant_id = ? AND idempotency_key = ?",
                (tenant_id, idempotency_key),
            ).fetchone()
            if existing:
                if existing["request_hash"] != request_hash:
                    raise IdempotencyConflict(
                        "task idempotency key was reused with a different request"
                    )
                row = db.execute(
                    "SELECT * FROM tasks WHERE task_id = ?", (existing["task_id"],)
                ).fetchone()
                task = _record(row)
                task["target_profile"] = json.loads(task["target_profile"])
                return task, False
            db.execute(
                """INSERT INTO tasks(task_id, tenant_id, trace_id, target_profile, status, max_execution_seconds)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    tenant_id,
                    trace_id,
                    _json(profile),
                    TaskStatus.QUEUED,
                    max_execution_seconds,
                ),
            )
            register_run(
                db,
                task_id,
                debug_owner or tenant_id,
                mode="debug" if debug_owner else "production",
                source=("cli" if operator_id == "cli-demo" else "workbench")
                if debug_owner
                else "api",
                operator=operator_id,
                use_model=use_model,
                preview=preview,
                expected_workflow=expected_workflow,
            )
            db.execute(
                "INSERT INTO task_requests(tenant_id, idempotency_key, request_hash, task_id) VALUES (?, ?, ?, ?)",
                (tenant_id, idempotency_key, request_hash, task_id),
            )
            db.execute(
                "INSERT INTO task_queue(task_id, status, available_at) VALUES (?, 'QUEUED', ?)",
                (task_id, datetime.now(timezone.utc).isoformat()),
            )
            row = db.execute(
                "SELECT * FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            task = _record(row)
            task["target_profile"] = json.loads(task["target_profile"])
            return task, True

    # 领取到期的排队任务或接管租约过期的任务。首次领取确定截止时间，重试沿用原期限。
    def claim_next_task(self, worker_id: str, lease_seconds: int = 60) -> dict | None:
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self.connect() as db:
            db.lock_writes()
            row = db.execute(
                """SELECT q.task_id, t.tenant_id, t.trace_id, t.target_profile, r.agent_code, r.execution_mode, r.use_model, r.resume_kind,
                          t.max_execution_seconds, q.attempts
                   FROM task_queue q JOIN tasks t USING(task_id) JOIN agent_run r USING(task_id)
                   WHERE q.available_at <= ? AND (
                       q.status = 'QUEUED' OR
                       (q.status = 'PROCESSING' AND q.lease_until < ?)
                   ) AND t.status NOT IN (?, ?, ?)
                   ORDER BY q.available_at, q.task_id LIMIT 1""",
                (
                    now_text,
                    now_text,
                    TaskStatus.CANCEL_REQUESTED,
                    TaskStatus.CANCELLED,
                    TaskStatus.FAILED,
                ),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                """UPDATE task_queue SET status = 'PROCESSING', attempts = attempts + 1,
                   lease_owner = ?, lease_until = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ?""",
                (worker_id, lease_until, row["task_id"]),
            )
            db.execute(
                """UPDATE tasks SET status = ?, deadline_at = COALESCE(deadline_at, ?),
                   updated_at = CURRENT_TIMESTAMP WHERE task_id = ? AND status != ?""",
                (
                    TaskStatus.RUNNING,
                    (now + timedelta(seconds=row["max_execution_seconds"])).isoformat(),
                    row["task_id"],
                    TaskStatus.CANCEL_REQUESTED,
                ),
            )
            result = _record(row)
            result["target_profile"] = json.loads(result["target_profile"])
            result["attempts"] += 1
            return result

    # 结束本次队列作业并释放租约，业务任务仍可能需要等待人工审核。
    def finish_task_job(
        self, task_id: str, worker_id: str, status: str = "SUCCEEDED"
    ) -> None:
        with self.connect() as db:
            db.lock_writes()
            updated = db.execute(
                """UPDATE task_queue SET status = ?, lease_owner = NULL,
                   lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ? AND lease_owner = ?""",
                (status, task_id, worker_id),
            )
            if (
                updated.rowcount
                and db.execute(
                    "SELECT resume_kind FROM agent_run WHERE task_id=?", (task_id,)
                ).one()["resume_kind"]
            ):
                db.execute(
                    "UPDATE agent_run SET resume_kind=NULL WHERE task_id=?", (task_id,)
                )
                self._refresh_task_status(db, task_id)

    # 按持有者和执行状态更新队列与任务，失去租约时返回 False。
    def stop_task_job(
        self, task_id: str, worker_id: str, status: str, error: str | None = None
    ) -> bool:
        with self.connect() as db:
            db.lock_writes()
            updated = db.execute(
                """UPDATE task_queue SET status = ?, last_error = ?, lease_owner = NULL,
                   lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ? AND lease_owner = ? AND status = 'PROCESSING'""",
                (status, error, task_id, worker_id),
            )
            if updated.rowcount != 1:
                return False
            current = db.execute(
                "SELECT status FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            final = (
                TaskStatus.CANCELLED
                if current["status"]
                in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED}
                else status
            )
            db.execute(
                "UPDATE tasks SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (final, error, task_id),
            )
            return True

    # 为当前持有者延长任务租约，更新不到记录时通知心跳线程停止。
    def renew_task_lease(
        self, task_id: str, worker_id: str, lease_seconds: int = 60
    ) -> bool:
        lease_until = (
            datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
        ).isoformat()
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE task_queue SET lease_until = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ? AND lease_owner = ? AND status = 'PROCESSING'""",
                (lease_until, task_id, worker_id),
            )
            return cursor.rowcount == 1

    # 先核对租约及取消标志，再按尝试次数决定延迟重排或标记最终失败。
    def fail_task_job(
        self,
        task_id: str,
        worker_id: str,
        error: str,
        *,
        max_attempts: int = 3,
        retry_delay_seconds: int = 5,
    ) -> str:
        with self.connect() as db:
            db.lock_writes()
            row = db.execute(
                """SELECT q.attempts, t.status AS task_status FROM task_queue q
                   JOIN tasks t USING(task_id) WHERE q.task_id = ? AND q.lease_owner = ?""",
                (task_id, worker_id),
            ).fetchone()
            if row is None:
                return "LEASE_LOST"
            if row["task_status"] in {
                TaskStatus.CANCEL_REQUESTED,
                TaskStatus.CANCELLED,
            }:
                db.execute(
                    """UPDATE task_queue SET status = 'CANCELLED', lease_owner = NULL,
                       lease_until = NULL, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?""",
                    (task_id,),
                )
                db.execute(
                    "UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                    (TaskStatus.CANCELLED, task_id),
                )
                return TaskStatus.CANCELLED
            if row["attempts"] >= max_attempts:
                db.execute(
                    """UPDATE task_queue SET status = 'FAILED', last_error = ?, lease_owner = NULL,
                       lease_until = NULL, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?""",
                    (error, task_id),
                )
                db.execute(
                    "UPDATE tasks SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                    (TaskStatus.FAILED, error, task_id),
                )
                return "FAILED"
            next_run = datetime.now(timezone.utc) + timedelta(
                seconds=retry_delay_seconds
            )
            db.execute(
                """UPDATE task_queue SET status = 'QUEUED', available_at = ?, last_error = ?,
                   lease_owner = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ?""",
                (next_run.isoformat(), error, task_id),
            )
            db.execute(
                "UPDATE tasks SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (TaskStatus.QUEUED, error, task_id),
            )
            return "QUEUED"

    # 读取队列作业的状态、尝试次数与租约，无记录返回 None。
    def get_task_job(self, task_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM task_queue WHERE task_id = ?", (task_id,)
            ).fetchone()
            return _record(row) if row else None

    # 为同步执行路径建立业务任务，异步提交由 enqueue_task 同时安排队列作业。
    def create_task(
        self,
        task_id: str,
        tenant_id: str,
        profile: dict,
        max_execution_seconds: int = 300,
    ) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO tasks(task_id, tenant_id, target_profile, status, deadline_at, max_execution_seconds) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    tenant_id,
                    _json(profile),
                    TaskStatus.QUEUED,
                    (
                        datetime.now(timezone.utc)
                        + timedelta(seconds=max_execution_seconds)
                    ).isoformat(),
                    max_execution_seconds,
                ),
            )
            register_run(db, task_id, tenant_id, source="direct", operator="local")

    # 读取任务详情。指定租户时附加租户条件，未找到则返回 None。
    def get_task(self, task_id: str, tenant_id: str | None = None) -> dict | None:
        with self.connect() as db:
            query = "SELECT * FROM tasks WHERE task_id = ?"
            params: tuple = (task_id,)
            if tenant_id is not None:
                query += " AND tenant_id = ?"
                params += (tenant_id,)
            row = db.execute(query, params).fetchone()
            if row is None:
                return None
            task = _record(row)
            task["target_profile"] = json.loads(task["target_profile"])
            return task

    # 更新任务阶段及错误信息，供同步执行与异常处理路径使用。
    def set_task_status(
        self, task_id: str, status: str, error: str | None = None
    ) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE tasks SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (status, error, task_id),
            )

    # 标记取消并处理尚未派发的工作，正在执行的操作由后续状态汇总判断是否结束。
    def request_cancel(self, task_id: str, tenant_id: str) -> bool:
        with self.connect() as db:
            db.lock_writes()
            row = db.execute(
                "SELECT status FROM tasks WHERE task_id = ? AND tenant_id = ?",
                (task_id, tenant_id),
            ).fetchone()
            if row is None:
                return False
            if row["status"] in {
                TaskStatus.COMPLETED,
                TaskStatus.PARTIAL_COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
            }:
                return True
            db.execute(
                "UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (TaskStatus.CANCEL_REQUESTED, task_id),
            )
            db.execute(
                """UPDATE task_queue SET status = 'CANCELLED', updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ? AND status = 'QUEUED'""",
                (task_id,),
            )
            db.execute(
                """UPDATE crm_commands SET status = 'CANCELLED',
                   error = 'cancelled before dispatch', updated_at = CURRENT_TIMESTAMP
                   WHERE item_id IN (SELECT item_id FROM review_items WHERE task_id = ?)
                     AND crm_record_id IS NULL AND status IN ('PENDING', 'UNKNOWN')""",
                (task_id,),
            )
            db.execute(
                """UPDATE crm_commands SET status = 'UNKNOWN',
                   error = 'worker lease expired during task cancellation; remote outcome requires reconciliation',
                   lease_owner = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE item_id IN (SELECT item_id FROM review_items WHERE task_id = ?)
                     AND status = 'PROCESSING' AND lease_until < ?""",
                (task_id, datetime.now(timezone.utc).isoformat()),
            )
            self._refresh_task_status(db, task_id)
            return True

    # 按企业键关联商机，保存本次候选、证据与审核快照，返回本轮审核项 ID 列表。
    def persist_review_items(
        self,
        task_id: str,
        tenant_id: str,
        scored_candidates: list[dict],
    ) -> list[str]:
        item_ids: list[str] = []
        with self.connect() as db:
            db.lock_writes()
            require_lease(db, task_id)
            task = db.execute(
                "SELECT status, deadline_at FROM tasks WHERE task_id = ? AND tenant_id = ?",
                (task_id, tenant_id),
            ).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._check_active(task)
            for row in scored_candidates:
                candidate = LeadCandidate.model_validate(row["candidate"])
                opportunity_id = hashlib.sha256(
                    f"{tenant_id}:{candidate.dedup_key}".encode("utf-8")
                ).hexdigest()
                db.insert_once(
                    """INSERT INTO opportunities(
                           opportunity_id, tenant_id, dedup_key, candidate_json,
                           match_json, score_json, status
                       ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        opportunity_id,
                        tenant_id,
                        candidate.dedup_key,
                        _json(candidate.model_dump(mode="json")),
                        _json(row["match"]),
                        _json(row["score"]),
                        "PENDING_REVIEW",
                    ),
                    "opportunity_id",
                )
                existing = db.execute(
                    "SELECT opportunity_id FROM opportunities WHERE tenant_id = ? AND dedup_key = ?",
                    (tenant_id, candidate.dedup_key),
                ).fetchone()
                opportunity_id = existing["opportunity_id"]
                item_id = hashlib.sha256(
                    f"{task_id}:{opportunity_id}".encode("utf-8")
                ).hexdigest()
                db.insert_once(
                    """INSERT INTO review_items(
                           item_id, task_id, opportunity_id, status,
                           candidate_json, match_json, score_json)
                       VALUES (?, ?, ?, 'PENDING', ?, ?, ?)""",
                    (
                        item_id,
                        task_id,
                        opportunity_id,
                        _json(candidate.model_dump(mode="json")),
                        _json(row["match"]),
                        _json(row["score"]),
                    ),
                    "item_id",
                )
                for evidence in candidate.evidence:
                    db.save_observation(
                        task_id,
                        opportunity_id,
                        str(evidence.source_url),
                        evidence.observed_at,
                        _json(evidence.model_dump(mode="json")),
                    )
                actual = db.execute(
                    "SELECT item_id FROM review_items WHERE task_id = ? AND opportunity_id = ?",
                    (task_id, opportunity_id),
                ).fetchone()
                item_ids.append(actual["item_id"])
            db.execute(
                "UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (
                    TaskStatus.WAITING_REVIEW if item_ids else TaskStatus.COMPLETED,
                    task_id,
                ),
            )
        return item_ids

    # 按租户、任务和筛选条件读取审核列表，展示本轮保留的候选快照。
    def list_review_items(
        self,
        task_id: str,
        tenant_id: str,
        *,
        min_score: int | None = None,
        max_score: int | None = None,
        industry: str | None = None,
        region: str | None = None,
        status: str | None = None,
        risk_flag: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT r.item_id, r.status AS review_status, r.version,
                          o.opportunity_id, COALESCE(r.candidate_json, o.candidate_json) AS candidate_json,
                          COALESCE(r.match_json, o.match_json) AS match_json,
                          COALESCE(r.score_json, o.score_json) AS score_json,
                          o.status AS opportunity_status, o.crm_record_id,
                          o.merged_into_opportunity_id, m.merge_request_id,
                          m.target_opportunity_id AS merge_target_opportunity_id,
                          m.status AS merge_status, m.version AS merge_version
                   FROM review_items r
                   JOIN tasks t ON t.task_id = r.task_id
                   JOIN opportunities o ON o.opportunity_id = r.opportunity_id
                   LEFT JOIN merge_requests m ON m.source_item_id = r.item_id
                   WHERE r.task_id = ? AND t.tenant_id = ? ORDER BY r.item_id""",
                (task_id, tenant_id),
            ).fetchall()
        items = []
        for row in rows:
            item = _record(row)
            for field in ("candidate_json", "match_json", "score_json"):
                item[field.removesuffix("_json")] = json.loads(item.pop(field))
            score = item["score"]["score"]
            candidate = item["candidate"]
            if min_score is not None and score < min_score:
                continue
            if max_score is not None and score > max_score:
                continue
            if industry and industry.casefold() not in {
                value.casefold() for value in candidate.get("industry", [])
            }:
                continue
            if (
                region
                and (candidate.get("location") or "").casefold() != region.casefold()
            ):
                continue
            if status and item["review_status"].casefold() != status.casefold():
                continue
            if risk_flag and risk_flag.casefold() not in {
                value.casefold() for value in item["score"].get("risk_flags", [])
            }:
                continue
            items.append(item)
        return items[offset : offset + limit]

    # 根据租户和审核项 ID 反查所属任务，供服务定位需要恢复的工作流。
    def get_review_item_task_id(self, item_id: str, tenant_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT r.task_id FROM review_items r
                   JOIN tasks t ON t.task_id = r.task_id
                   WHERE r.item_id = ? AND t.tenant_id = ?""",
                (item_id, tenant_id),
            ).fetchone()
            return row["task_id"] if row else None

    # 校验合并申请所属租户、版本与当前状态，按审批结论更新申请和相关商机。
    def decide_merge_request(
        self,
        *,
        merge_request_id: str,
        tenant_id: str,
        reviewer_id: str,
        decision: str,
        comment: str | None,
        expected_version: int,
        idempotency_key: str,
    ) -> dict:
        if decision not in {"confirm", "reject"}:
            raise ValueError("merge decision must be confirm or reject")
        decision_data = {
            "decision": decision,
            "reviewer_id": reviewer_id,
            "comment": comment,
        }
        request_hash = _hash({"merge_request_id": merge_request_id, **decision_data})
        scoped_key = _hash({"tenant_id": tenant_id, "key": idempotency_key})
        with self.connect() as db:
            db.lock_writes()
            row = db.execute(
                """SELECT * FROM merge_requests
                   WHERE merge_request_id = ? AND tenant_id = ?""",
                (merge_request_id, tenant_id),
            ).fetchone()
            if row is None:
                raise KeyError("merge request not found")
            prior = db.execute(
                "SELECT request_hash, decision_json FROM merge_request_history WHERE idempotency_key = ?",
                (scoped_key,),
            ).fetchone()
            if prior:
                if prior["request_hash"] != request_hash:
                    raise IdempotencyConflict(
                        "idempotency key was reused with a different request"
                    )
                return json.loads(prior["decision_json"])
            if row["version"] != expected_version:
                raise ReviewConflict("merge request version is stale")
            if row["status"] != "PENDING":
                raise ReviewConflict("merge request is already decided")

            target = db.execute(
                """SELECT status, merged_into_opportunity_id FROM opportunities
                   WHERE opportunity_id = ? AND tenant_id = ?""",
                (row["target_opportunity_id"], tenant_id),
            ).fetchone()
            if (
                target is None
                or target["status"] == "MERGED"
                or target["merged_into_opportunity_id"]
            ):
                raise ReviewConflict("merge target is no longer an active opportunity")

            status = "CONFIRMED" if decision == "confirm" else "REJECTED"
            result = {
                "merge_request_id": merge_request_id,
                **decision_data,
                "source_opportunity_id": row["source_opportunity_id"],
                "target_opportunity_id": row["target_opportunity_id"],
                "status": status,
                "version": expected_version + 1,
            }
            db.execute(
                """UPDATE merge_requests SET status = ?, version = ?, decision_json = ?,
                   updated_at = CURRENT_TIMESTAMP WHERE merge_request_id = ? AND version = ?""",
                (
                    status,
                    expected_version + 1,
                    _json(result),
                    merge_request_id,
                    expected_version,
                ),
            )
            db.execute(
                """UPDATE review_items SET status = ?, version = version + 1,
                   decision_json = ? WHERE item_id = ? AND status = 'MERGE_DUPLICATE'""",
                (
                    "MERGED" if decision == "confirm" else "MERGE_REJECTED",
                    _json(result),
                    row["source_item_id"],
                ),
            )
            db.execute(
                """UPDATE opportunities SET status = ?, merged_into_opportunity_id = ?
                   WHERE opportunity_id = ?""",
                (
                    "MERGED" if decision == "confirm" else "MERGE_REJECTED",
                    row["target_opportunity_id"] if decision == "confirm" else None,
                    row["source_opportunity_id"],
                ),
            )
            db.execute(
                """INSERT INTO merge_request_history(
                       merge_request_id, idempotency_key, request_hash, decision_json
                   ) VALUES (?, ?, ?, ?)""",
                (merge_request_id, scoped_key, request_hash, _json(result)),
            )
            task = db.execute(
                "SELECT task_id FROM review_items WHERE item_id = ?",
                (row["source_item_id"],),
            ).fetchone()
            self._refresh_task_status(db, task["task_id"])
            return result

    # 在事务内校验幂等键和版本，保存审核决定，并按动作创建补查任务、合并申请或 CRM 命令。
    def submit_review(
        self,
        *,
        item_id: str,
        tenant_id: str,
        reviewer_id: str,
        decision: str,
        comment: str | None,
        expected_version: int,
        idempotency_key: str,
        crm_action: str | None,
        requested_fields: list[str] | None = None,
        merge_target_opportunity_id: str | None = None,
        defer_resume: bool = False,
    ) -> dict:
        allowed = {
            ReviewDecision.APPROVED,
            ReviewDecision.REJECTED,
            ReviewDecision.NEED_MORE_DATA,
            ReviewDecision.MERGE_DUPLICATE,
        }
        if decision not in allowed:
            raise ValueError(f"unsupported decision: {decision}")
        requested_fields = sorted(
            {value.strip() for value in (requested_fields or []) if value.strip()}
        )
        if decision == ReviewDecision.NEED_MORE_DATA and not requested_fields:
            raise ValueError("requested_fields is required for need_more_data")
        if decision != ReviewDecision.NEED_MORE_DATA and requested_fields:
            raise ValueError("requested_fields is only valid for need_more_data")
        if (
            decision == ReviewDecision.MERGE_DUPLICATE
            and not merge_target_opportunity_id
        ):
            raise ValueError(
                "merge_target_opportunity_id is required for merge_duplicate"
            )
        if decision != ReviewDecision.MERGE_DUPLICATE and merge_target_opportunity_id:
            raise ValueError(
                "merge_target_opportunity_id is only valid for merge_duplicate"
            )
        decision_data = {
            "decision": decision,
            "comment": comment,
            "reviewer_id": reviewer_id,
            "crm_action": crm_action,
            "requested_fields": requested_fields,
            "merge_target_opportunity_id": merge_target_opportunity_id,
        }
        request_hash = _hash({"item_id": item_id, **decision_data})
        scoped_idempotency_key = _hash({"tenant_id": tenant_id, "key": idempotency_key})

        with self.connect() as db:
            db.lock_writes()
            row = db.execute(
                """SELECT r.*, o.tenant_id, o.dedup_key,
                          COALESCE(r.candidate_json, o.candidate_json) AS review_candidate_json
                   FROM review_items r JOIN opportunities o USING(opportunity_id)
                   WHERE r.item_id = ? AND o.tenant_id = ?""",
                (item_id, tenant_id),
            ).fetchone()
            if row is None:
                raise KeyError("review item not found")
            task = db.execute(
                "SELECT status FROM tasks WHERE task_id = ?", (row["task_id"],)
            ).fetchone()
            if task["status"] in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED}:
                raise ReviewConflict("task cancellation prevents new review decisions")

            prior = db.execute(
                "SELECT request_hash, decision_json FROM review_history WHERE idempotency_key = ?",
                (scoped_idempotency_key,),
            ).fetchone()
            if prior:
                if prior["request_hash"] != request_hash:
                    raise IdempotencyConflict(
                        "idempotency key was reused with a different request"
                    )
                return json.loads(prior["decision_json"])

            if row["version"] != expected_version:
                raise ReviewConflict("review item version is stale")
            if row["status"] != "PENDING":
                raise ReviewConflict("review item is already decided")

            merge_request_id = None
            if decision == ReviewDecision.MERGE_DUPLICATE:
                target = db.execute(
                    """SELECT opportunity_id FROM opportunities
                       WHERE opportunity_id = ? AND tenant_id = ?
                         AND status != 'MERGED' AND merged_into_opportunity_id IS NULL""",
                    (merge_target_opportunity_id, tenant_id),
                ).fetchone()
                if (
                    target is None
                    or merge_target_opportunity_id == row["opportunity_id"]
                ):
                    raise ReviewConflict(
                        "merge target must be another opportunity in the same tenant"
                    )
                merge_request_id = str(uuid4())

            followup_task_id = None
            if decision == ReviewDecision.NEED_MORE_DATA:
                parent = db.execute(
                    "SELECT target_profile, trace_id, max_execution_seconds FROM tasks WHERE task_id = ?",
                    (row["task_id"],),
                ).fetchone()
                parent_profile = json.loads(parent["target_profile"])
                candidate = json.loads(row["review_candidate_json"])
                parent_profile.update(
                    {
                        "target_company_domain": candidate["domain"],
                        "target_company_name": candidate["company_name"],
                        "requested_fields": requested_fields,
                        "industry": candidate.get("industry")
                        or parent_profile["industry"],
                        "regions": [candidate["location"]]
                        if candidate.get("location")
                        else parent_profile.get("regions", []),
                    }
                )
                followup_profile = TargetProfile.model_validate(
                    parent_profile
                ).model_dump(mode="json")
                followup_task_id = str(uuid4())
                followup_key = f"follow-up:{item_id}"
                db.execute(
                    """INSERT INTO tasks(
                           task_id, tenant_id, trace_id, target_profile, status,
                           parent_task_id, parent_review_item_id, max_execution_seconds
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        followup_task_id,
                        tenant_id,
                        parent["trace_id"],
                        _json(followup_profile),
                        TaskStatus.QUEUED,
                        row["task_id"],
                        item_id,
                        parent["max_execution_seconds"],
                    ),
                )
                register_run(
                    db,
                    followup_task_id,
                    tenant_id,
                    source="followup",
                    operator=reviewer_id,
                )
                db.execute(
                    """INSERT INTO task_requests(tenant_id, idempotency_key, request_hash, task_id)
                       VALUES (?, ?, ?, ?)""",
                    (
                        tenant_id,
                        followup_key,
                        _hash({"tenant_id": tenant_id, "profile": followup_profile}),
                        followup_task_id,
                    ),
                )
                db.execute(
                    "INSERT INTO task_queue(task_id, status, available_at) VALUES (?, 'QUEUED', ?)",
                    (followup_task_id, datetime.now(timezone.utc).isoformat()),
                )
                db.execute(
                    """INSERT INTO followup_requests(item_id, followup_task_id, requested_fields)
                       VALUES (?, ?, ?)""",
                    (item_id, followup_task_id, _json(requested_fields)),
                )

            new_version = expected_version + 1
            result = {
                "item_id": item_id,
                **decision_data,
                "version": new_version,
                "status": decision.upper(),
            }
            if followup_task_id:
                result["followup_task_id"] = followup_task_id
            if merge_request_id:
                result["merge_request_id"] = merge_request_id
            db.execute(
                """UPDATE review_items SET status = ?, version = ?, decision_json = ?
                   WHERE item_id = ? AND version = ?""",
                (
                    decision.upper(),
                    new_version,
                    _json(result),
                    item_id,
                    expected_version,
                ),
            )
            db.execute(
                """INSERT INTO review_history(item_id, idempotency_key, request_hash, decision_json)
                   VALUES (?, ?, ?, ?)""",
                (item_id, scoped_idempotency_key, request_hash, _json(result)),
            )
            db.execute(
                "UPDATE opportunities SET status = ? WHERE opportunity_id = ?",
                (
                    "APPROVED"
                    if decision == ReviewDecision.APPROVED
                    else decision.upper(),
                    row["opportunity_id"],
                ),
            )
            if merge_request_id:
                db.execute(
                    """INSERT INTO merge_requests(
                           merge_request_id, tenant_id, source_item_id,
                           source_opportunity_id, target_opportunity_id, status
                       ) VALUES (?, ?, ?, ?, ?, 'PENDING')""",
                    (
                        merge_request_id,
                        tenant_id,
                        item_id,
                        row["opportunity_id"],
                        merge_target_opportunity_id,
                    ),
                )
            if decision == ReviewDecision.APPROVED:
                payload = {
                    "tenant_id": tenant_id,
                    "opportunity_id": row["opportunity_id"],
                    "dedup_key": row["dedup_key"],
                    "candidate": json.loads(row["review_candidate_json"]),
                    "crm_action": crm_action or "create_or_update",
                }
                # 该键由租户、企业去重键、目标系统和动作决定，重复投递同一业务操作沿用相同的键。
                crm_key = hashlib.sha256(
                    f"{tenant_id}:{row['dedup_key']}:mock-crm:{payload['crm_action']}".encode(
                        "utf-8"
                    )
                ).hexdigest()
                db.insert_once(
                    """INSERT INTO crm_commands(
                           idempotency_key, item_id, request_hash, payload_json, status
                       ) VALUES (?, ?, ?, ?, 'PENDING')""",
                    (crm_key, item_id, _hash(payload), _json(payload)),
                    "idempotency_key",
                )
                db.execute(
                    "UPDATE opportunities SET status = 'SYNC_PENDING' WHERE opportunity_id = ?",
                    (row["opportunity_id"],),
                )

            append_event(
                db,
                row["task_id"],
                "decision",
                item=item_id,
                decision=decision,
                operator=reviewer_id,
            )
            self._refresh_task_status(db, row["task_id"])
            if (
                defer_resume
                and not db.execute(
                    "SELECT 1 FROM review_items WHERE task_id=? AND status='PENDING'",
                    (row["task_id"],),
                ).first()
            ):
                # 审核与恢复指令原子提交，API 进程不调用 LangGraph。
                self._queue_resume(db, row["task_id"], "review")
            return result

    @staticmethod
    def _queue_resume(db, task_id, kind):
        job = db.execute(
            "SELECT status FROM task_queue WHERE task_id=?", (task_id,)
        ).first()
        if job and job["status"] in ("PROCESSING", "QUEUED"):
            raise ReviewConflict("Task is still running. Refresh and retry")
        now = datetime.now(timezone.utc).isoformat()
        if job:
            db.execute(
                """UPDATE task_queue SET status='QUEUED', attempts=0, last_error=NULL,
                        available_at=?, lease_owner=NULL,lease_until=NULL WHERE task_id=?""",
                (now, task_id),
            )
        else:
            db.execute(
                "INSERT INTO task_queue(task_id,status,available_at) VALUES (?,'QUEUED',?)",
                (task_id, now),
            )
        db.execute(
            "UPDATE agent_run SET resume_kind=? WHERE task_id=?", (kind, task_id)
        )
        db.execute(
            "UPDATE tasks SET status='QUEUED',error=NULL WHERE task_id=?", (task_id,)
        )

    def queue_resume(self, task_id, tenant_id, kind):
        with self.connect() as db:
            db.lock_writes()
            row = db.execute(
                "SELECT status FROM tasks WHERE task_id=? AND tenant_id=?",
                (task_id, tenant_id),
            ).first()
            if not row or row["status"] in (
                TaskStatus.CANCELLED,
                TaskStatus.CANCEL_REQUESTED,
            ):
                raise ValueError("Task is not resumable")
            self._queue_resume(db, task_id, kind)

    # 根据审核项和 CRM 命令汇总任务状态，取消优先，仍有未决事项时继续等待。
    @staticmethod
    def _refresh_task_status(db: Session, task_id: str) -> None:
        statuses = {
            row["status"]
            for row in db.execute(
                "SELECT status FROM review_items WHERE task_id = ?", (task_id,)
            )
        }
        command_statuses = {
            row["status"]
            for row in db.execute(
                """SELECT c.status FROM crm_commands c JOIN review_items r USING(item_id)
                   WHERE r.task_id = ?""",
                (task_id,),
            )
        }
        task = db.execute(
            "SELECT status FROM tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        job = db.execute(
            "SELECT q.status,r.resume_kind FROM task_queue q JOIN agent_run r USING(task_id) WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if task and task["status"] == TaskStatus.CANCEL_REQUESTED:
            is_running = (
                job and job["status"] == "PROCESSING"
            ) or "PROCESSING" in command_statuses
            task_status = (
                TaskStatus.CANCEL_REQUESTED if is_running else TaskStatus.CANCELLED
            )
        elif task and task["status"] == TaskStatus.CANCELLED:
            task_status = TaskStatus.CANCELLED
        elif job and job["resume_kind"] and job["status"] in ("QUEUED", "PROCESSING"):
            task_status = (
                TaskStatus.QUEUED if job["status"] == "QUEUED" else TaskStatus.RUNNING
            )
        elif statuses & {
            "PENDING",
            "NEED_MORE_DATA",
            "MERGE_DUPLICATE",
        } or command_statuses & {"PENDING", "UNKNOWN", "PROCESSING"}:
            task_status = TaskStatus.WAITING_REVIEW
        elif command_statuses & {"FAILED", "UNKNOWN"}:
            task_status = TaskStatus.PARTIAL_COMPLETED
        else:
            task_status = TaskStatus.COMPLETED
        db.execute(
            "UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
            (task_status, task_id),
        )

    # 查找待执行、结果未知或租约过期的命令，跳过取消中的任务，可限定单个审核项。
    def pending_crm_commands(
        self,
        item_id: str | None = None,
        *,
        limit: int | None = None,
        automatic: bool = False,
    ) -> list[dict]:
        with self.connect() as db:
            query = """SELECT c.*, a.execution_mode FROM crm_commands c
                       JOIN review_items ri ON ri.item_id=c.item_id JOIN agent_run a ON a.task_id=ri.task_id WHERE
                       (c.status IN ('PENDING', 'UNKNOWN')
                       OR (c.status = 'PROCESSING' AND c.lease_until < ?))
                       AND (c.crm_record_id IS NOT NULL OR NOT EXISTS (
                           SELECT 1 FROM review_items r JOIN tasks t USING(task_id)
                           WHERE r.item_id = c.item_id AND t.status IN (?, ?)
                       ))"""
            params: tuple = (
                datetime.now(timezone.utc).isoformat(),
                TaskStatus.CANCEL_REQUESTED,
                TaskStatus.CANCELLED,
            )
            if item_id:
                query += " AND c.item_id = ?"
                params += (item_id,)
            if automatic:
                query += " AND (c.status!='UNKNOWN' OR c.lease_until IS NULL OR c.lease_until<=?)"
                params += (datetime.now(timezone.utc).isoformat(),)
            query += " ORDER BY c.created_at,c.idempotency_key"
            if limit is not None:
                query += " LIMIT ?"
                params += (max(0, limit),)
            return [_record(row) for row in db.execute(query, params).fetchall()]

    # 尝试取得 CRM 命令的处理权，先将执行超时的命令标为结果未知。
    def claim_crm_command(
        self,
        idempotency_key: str,
        worker_id: str,
        lease_seconds: int = 60,
        *,
        automatic: bool = False,
    ) -> bool:
        now = datetime.now(timezone.utc)
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self.connect() as db:
            db.lock_writes()
            db.execute(
                """UPDATE crm_commands SET status = 'UNKNOWN',
                   error = 'worker lease expired; remote outcome is unknown',
                   lease_owner = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE idempotency_key = ? AND status = 'PROCESSING'
                     AND lease_until < ?""",
                (idempotency_key, now.isoformat()),
            )
            task = db.execute(
                """SELECT t.task_id, t.status,c.crm_record_id FROM crm_commands c
                   JOIN review_items r USING(item_id) JOIN tasks t USING(task_id)
                   WHERE c.idempotency_key = ?""",
                (idempotency_key,),
            ).fetchone()
            if task is None:
                raise KeyError("CRM command not found")
            if not task["crm_record_id"] and task["status"] in {
                TaskStatus.CANCEL_REQUESTED,
                TaskStatus.CANCELLED,
            }:
                self._refresh_task_status(db, task["task_id"])
                return False
            cursor = db.execute(
                """UPDATE crm_commands SET status = 'PROCESSING', lease_owner = ?,
                   lease_until = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE idempotency_key = ? AND status IN ('PENDING', 'UNKNOWN')
                     AND (?=0 OR status!='UNKNOWN' OR lease_until IS NULL OR lease_until<=?)""",
                (
                    worker_id,
                    lease_until,
                    idempotency_key,
                    int(automatic),
                    now.isoformat(),
                ),
            )
            return cursor.rowcount == 1

    # 仅允许当前持有者为执行中的命令续租，返回值表示是否成功。
    def renew_crm_lease(
        self, idempotency_key: str, worker_id: str, lease_seconds: int = 60
    ) -> bool:
        lease_until = (
            datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
        ).isoformat()
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE crm_commands SET lease_until = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE idempotency_key = ? AND lease_owner = ? AND status = 'PROCESSING'""",
                (lease_until, idempotency_key, worker_id),
            )
            return cursor.rowcount == 1

    def stage_crm_receipt(self, key, owner, record_id):
        """远端成功后先单独提交回执，后续同步失败时只补本地事务。"""
        if not isinstance(record_id, str) or not record_id.strip():
            raise ValueError("CRM returned an empty receipt")
        with self.connect() as db:
            changed = db.execute(
                """UPDATE crm_commands SET crm_record_id=?,updated_at=CURRENT_TIMESTAMP
                WHERE idempotency_key=? AND lease_owner=? AND status='PROCESSING'
                AND (crm_record_id IS NULL OR crm_record_id=?)""",
                (record_id, key, owner, record_id),
            )
            if not changed.rowcount:
                raise LeaseLost("CRM receipt lease changed")

    def defer_crm_completion(self, key, owner):
        with self.connect() as db:
            db.execute(
                """UPDATE crm_commands SET status='UNKNOWN',lease_owner=NULL,lease_until=?,
                error='Local completion interrupted',updated_at=CURRENT_TIMESTAMP
                WHERE idempotency_key=? AND status='PROCESSING' AND lease_owner=?""",
                (
                    (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
                    key,
                    owner,
                ),
            )

    # 核验租约后保存成功、失败或结果未知的回执，同步更新商机与任务状态。
    def complete_crm_command(
        self,
        idempotency_key: str,
        worker_id: str,
        crm_record_id: str | None,
        error: str | None = None,
        outcome_unknown: bool = False,
    ) -> None:
        status = "UNKNOWN" if outcome_unknown else "FAILED" if error else "SUCCEEDED"
        with self.connect() as db:
            db.lock_writes()
            command = db.execute(
                "SELECT item_id FROM crm_commands WHERE idempotency_key = ? AND lease_owner = ? AND status = 'PROCESSING'",
                (idempotency_key, worker_id),
            ).fetchone()
            if command is None:
                raise LeaseLost("CRM command lease is no longer owned by this worker")
            cursor = db.execute(
                """UPDATE crm_commands SET status = ?, crm_record_id = ?, error = ?,
                   lease_owner = NULL, lease_until = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE idempotency_key = ? AND lease_owner = ? AND status = 'PROCESSING'""",
                (
                    status,
                    crm_record_id,
                    error,
                    (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
                    if outcome_unknown
                    else None,
                    idempotency_key,
                    worker_id,
                ),
            )
            if cursor.rowcount != 1:
                raise LeaseLost("CRM command lease is no longer owned by this worker")
            db.execute(
                """UPDATE opportunities SET status = ?, crm_record_id = (
                       SELECT crm_record_id FROM crm_commands WHERE idempotency_key = ?
                   ) WHERE opportunity_id = (
                       SELECT opportunity_id FROM review_items WHERE item_id = ?
                   )""",
                (
                    "SYNC_UNKNOWN"
                    if outcome_unknown
                    else "SYNC_FAILED"
                    if error
                    else "SYNCED",
                    idempotency_key,
                    command["item_id"],
                ),
            )
            task = db.execute(
                "SELECT task_id FROM review_items WHERE item_id = ?",
                (command["item_id"],),
            ).fetchone()
            self._refresh_task_status(db, task["task_id"])

    # 按幂等键读取单条 CRM 命令，供查询同步结果和排查重复请求。
    def get_crm_command(self, idempotency_key: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM crm_commands WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return _record(row) if row else None
