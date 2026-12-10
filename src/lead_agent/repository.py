from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from lead_agent.models import LeadCandidate, ReviewDecision, TargetProfile, TaskStatus


class TaskCancelled(Exception):
    pass


class TaskDeadlineExceeded(Exception):
    pass


class ReviewConflict(Exception):
    pass


class IdempotencyConflict(Exception):
    pass


class LeaseLost(Exception):
    pass


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _hash(value: object) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


class AgentRepository:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
        except Exception:
            connection.rollback()
            raise
        else:
            if connection.in_transaction:
                connection.commit()
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    trace_id TEXT,
                    target_profile TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    parent_task_id TEXT REFERENCES tasks(task_id),
                    parent_review_item_id TEXT REFERENCES review_items(item_id),
                    model_call_count INTEGER NOT NULL DEFAULT 0,
                    model_failed_calls INTEGER NOT NULL DEFAULT 0,
                    model_input_tokens INTEGER NOT NULL DEFAULT 0,
                    model_output_tokens INTEGER NOT NULL DEFAULT 0,
                    model_usage_unknown_calls INTEGER NOT NULL DEFAULT 0,
                    model_duration_ms REAL NOT NULL DEFAULT 0,
                    deadline_at TEXT,
                    max_execution_seconds INTEGER NOT NULL DEFAULT 300,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS task_requests (
                    tenant_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    task_id TEXT NOT NULL REFERENCES tasks(task_id),
                    PRIMARY KEY (tenant_id, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS task_queue (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id),
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    lease_owner TEXT,
                    lease_until TEXT,
                    last_error TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS opportunities (
                    opportunity_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    dedup_key TEXT NOT NULL,
                    candidate_json TEXT NOT NULL,
                    match_json TEXT NOT NULL,
                    score_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    crm_record_id TEXT,
                    merged_into_opportunity_id TEXT REFERENCES opportunities(opportunity_id),
                    UNIQUE (tenant_id, dedup_key)
                );
                CREATE TABLE IF NOT EXISTS review_items (
                    item_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL REFERENCES tasks(task_id),
                    opportunity_id TEXT NOT NULL REFERENCES opportunities(opportunity_id),
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    decision_json TEXT,
                    candidate_json TEXT,
                    match_json TEXT,
                    score_json TEXT,
                    UNIQUE (task_id, opportunity_id)
                );
                CREATE TABLE IF NOT EXISTS source_observations (
                    task_id TEXT NOT NULL REFERENCES tasks(task_id),
                    opportunity_id TEXT NOT NULL REFERENCES opportunities(opportunity_id),
                    source_url TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    PRIMARY KEY (task_id, opportunity_id, source_url, observed_at)
                );
                CREATE TABLE IF NOT EXISTS extraction_results (
                    task_id TEXT NOT NULL REFERENCES tasks(task_id),
                    candidate_key TEXT NOT NULL,
                    source_hash TEXT NOT NULL,
                    facts_json TEXT NOT NULL,
                    PRIMARY KEY (task_id, candidate_key)
                );
                CREATE TABLE IF NOT EXISTS review_history (
                    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT NOT NULL REFERENCES review_items(item_id),
                    idempotency_key TEXT NOT NULL UNIQUE,
                    request_hash TEXT NOT NULL,
                    decision_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS crm_commands (
                    idempotency_key TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL REFERENCES review_items(item_id),
                    request_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    crm_record_id TEXT,
                    error TEXT,
                    lease_owner TEXT,
                    lease_until TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS followup_requests (
                    item_id TEXT PRIMARY KEY REFERENCES review_items(item_id),
                    followup_task_id TEXT NOT NULL UNIQUE REFERENCES tasks(task_id),
                    requested_fields TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS merge_requests (
                    merge_request_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    source_item_id TEXT NOT NULL UNIQUE REFERENCES review_items(item_id),
                    source_opportunity_id TEXT NOT NULL REFERENCES opportunities(opportunity_id),
                    target_opportunity_id TEXT NOT NULL REFERENCES opportunities(opportunity_id),
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    decision_json TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS merge_request_history (
                    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    merge_request_id TEXT NOT NULL REFERENCES merge_requests(merge_request_id),
                    idempotency_key TEXT NOT NULL UNIQUE,
                    request_hash TEXT NOT NULL,
                    decision_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            task_columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
            for name, declaration in (
                ("trace_id", "TEXT"),
                ("parent_task_id", "TEXT REFERENCES tasks(task_id)"),
                ("parent_review_item_id", "TEXT REFERENCES review_items(item_id)"),
                ("model_call_count", "INTEGER NOT NULL DEFAULT 0"),
                ("model_failed_calls", "INTEGER NOT NULL DEFAULT 0"),
                ("model_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
                ("model_output_tokens", "INTEGER NOT NULL DEFAULT 0"),
                ("model_usage_unknown_calls", "INTEGER NOT NULL DEFAULT 0"),
                ("model_duration_ms", "REAL NOT NULL DEFAULT 0"),
                ("deadline_at", "TEXT"),
                ("max_execution_seconds", "INTEGER NOT NULL DEFAULT 300"),
            ):
                if name not in task_columns:
                    db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {declaration}")
            review_columns = {row["name"] for row in db.execute("PRAGMA table_info(review_items)")}
            for name in ("candidate_json", "match_json", "score_json"):
                if name not in review_columns:
                    db.execute(f"ALTER TABLE review_items ADD COLUMN {name} TEXT")
            opportunity_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(opportunities)")
            }
            if "merged_into_opportunity_id" not in opportunity_columns:
                db.execute(
                    "ALTER TABLE opportunities ADD COLUMN merged_into_opportunity_id TEXT"
                )
            crm_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(crm_commands)")
            }
            if "lease_owner" not in crm_columns:
                db.execute("ALTER TABLE crm_commands ADD COLUMN lease_owner TEXT")
            if "lease_until" not in crm_columns:
                db.execute("ALTER TABLE crm_commands ADD COLUMN lease_until TEXT")

    def start_model_call(self, task_id: str, max_calls: int) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT model_call_count, status, deadline_at FROM tasks WHERE task_id = ?", (task_id,)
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

    @staticmethod
    def _check_active(row: sqlite3.Row) -> None:
        if row["status"] in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED}:
            raise TaskCancelled("task cancellation requested")
        if row["deadline_at"] and datetime.fromisoformat(row["deadline_at"]) <= datetime.now(timezone.utc):
            raise TaskDeadlineExceeded("task execution deadline exceeded")

    def check_task_active(self, task_id: str, tenant_id: str) -> None:
        with self.connect() as db:
            row = db.execute(
                "SELECT status, deadline_at FROM tasks WHERE task_id = ? AND tenant_id = ?",
                (task_id, tenant_id),
            ).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._check_active(row)

    def get_extraction_result(self, task_id: str, candidate_key: str, source_hash: str) -> dict | None:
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

    def save_extraction_result(self, task_id: str, candidate_key: str, source_hash: str, facts: dict) -> None:
        with self.connect() as db:
            db.execute(
                """INSERT INTO extraction_results(task_id, candidate_key, source_hash, facts_json)
                   VALUES (?, ?, ?, ?) ON CONFLICT(task_id, candidate_key) DO NOTHING""",
                (task_id, candidate_key, source_hash, _json(facts)),
            )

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

    def enqueue_task(
        self,
        *,
        task_id: str,
        tenant_id: str,
        profile: dict,
        idempotency_key: str,
        trace_id: str | None = None,
        max_execution_seconds: int = 300,
    ) -> tuple[dict, bool]:
        request_hash = _hash({"tenant_id": tenant_id, "profile": profile})
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT request_hash, task_id FROM task_requests WHERE tenant_id = ? AND idempotency_key = ?",
                (tenant_id, idempotency_key),
            ).fetchone()
            if existing:
                if existing["request_hash"] != request_hash:
                    raise IdempotencyConflict("task idempotency key was reused with a different request")
                row = db.execute("SELECT * FROM tasks WHERE task_id = ?", (existing["task_id"],)).fetchone()
                task = dict(row)
                task["target_profile"] = json.loads(task["target_profile"])
                return task, False
            db.execute(
                """INSERT INTO tasks(task_id, tenant_id, trace_id, target_profile, status, max_execution_seconds)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (task_id, tenant_id, trace_id, _json(profile), TaskStatus.QUEUED, max_execution_seconds),
            )
            db.execute(
                "INSERT INTO task_requests(tenant_id, idempotency_key, request_hash, task_id) VALUES (?, ?, ?, ?)",
                (tenant_id, idempotency_key, request_hash, task_id),
            )
            db.execute(
                "INSERT INTO task_queue(task_id, status) VALUES (?, 'QUEUED')", (task_id,)
            )
            row = db.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            task = dict(row)
            task["target_profile"] = json.loads(task["target_profile"])
            return task, True

    def claim_next_task(
        self, worker_id: str, lease_seconds: int = 60
    ) -> dict | None:
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT q.task_id, t.tenant_id, t.trace_id, t.target_profile,
                          t.max_execution_seconds, q.attempts
                   FROM task_queue q JOIN tasks t USING(task_id)
                   WHERE q.available_at <= ? AND (
                       q.status = 'QUEUED' OR
                       (q.status = 'PROCESSING' AND q.lease_until < ?)
                   ) AND t.status NOT IN (?, ?, ?)
                   ORDER BY q.available_at, q.task_id LIMIT 1""",
                (now_text, now_text, TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED, TaskStatus.FAILED),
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
                (TaskStatus.RUNNING,
                 (now + timedelta(seconds=row["max_execution_seconds"])).isoformat(),
                 row["task_id"], TaskStatus.CANCEL_REQUESTED),
            )
            result = dict(row)
            result["target_profile"] = json.loads(result["target_profile"])
            result["attempts"] += 1
            return result

    def finish_task_job(
        self, task_id: str, worker_id: str, status: str = "SUCCEEDED"
    ) -> None:
        with self.connect() as db:
            db.execute(
                """UPDATE task_queue SET status = ?, lease_owner = NULL,
                   lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ? AND lease_owner = ?""",
                (status, task_id, worker_id),
            )

    def stop_task_job(self, task_id: str, worker_id: str, status: str, error: str | None = None) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                """UPDATE task_queue SET status = ?, last_error = ?, lease_owner = NULL,
                   lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE task_id = ? AND lease_owner = ? AND status = 'PROCESSING'""",
                (status, error, task_id, worker_id),
            )
            if updated.rowcount != 1:
                return False
            current = db.execute("SELECT status FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            final = TaskStatus.CANCELLED if current["status"] in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED} else status
            db.execute(
                "UPDATE tasks SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (final, error, task_id),
            )
            return True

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
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT q.attempts, t.status AS task_status FROM task_queue q
                   JOIN tasks t USING(task_id) WHERE q.task_id = ? AND q.lease_owner = ?""",
                (task_id, worker_id),
            ).fetchone()
            if row is None:
                return "LEASE_LOST"
            if row["task_status"] in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED}:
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
            next_run = datetime.now(timezone.utc) + timedelta(seconds=retry_delay_seconds)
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

    def get_task_job(self, task_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM task_queue WHERE task_id = ?", (task_id,)).fetchone()
            return dict(row) if row else None

    def create_task(self, task_id: str, tenant_id: str, profile: dict, max_execution_seconds: int = 300) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO tasks(task_id, tenant_id, target_profile, status, deadline_at, max_execution_seconds) VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, tenant_id, _json(profile), TaskStatus.QUEUED,
                 (datetime.now(timezone.utc) + timedelta(seconds=max_execution_seconds)).isoformat(),
                 max_execution_seconds),
            )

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
            task = dict(row)
            task["target_profile"] = json.loads(task["target_profile"])
            return task

    def set_task_status(self, task_id: str, status: str, error: str | None = None) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE tasks SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (status, error, task_id),
            )

    def request_cancel(self, task_id: str, tenant_id: str) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status FROM tasks WHERE task_id = ? AND tenant_id = ?",
                (task_id, tenant_id),
            ).fetchone()
            if row is None:
                return False
            if row["status"] in {TaskStatus.COMPLETED, TaskStatus.PARTIAL_COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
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
                     AND status IN ('PENDING', 'UNKNOWN')""",
                (task_id,),
            )
            db.execute(
                """UPDATE crm_commands SET status = 'UNKNOWN',
                   error = 'worker lease expired during task cancellation; remote outcome requires reconciliation',
                   lease_owner = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE item_id IN (SELECT item_id FROM review_items WHERE task_id = ?)
                     AND status = 'PROCESSING' AND julianday(lease_until) < julianday('now')""",
                (task_id,),
            )
            self._refresh_task_status(db, task_id)
            return True

    def persist_review_items(
        self,
        task_id: str,
        tenant_id: str,
        scored_candidates: list[dict],
    ) -> list[str]:
        item_ids: list[str] = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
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
                db.execute(
                    """INSERT INTO opportunities(
                           opportunity_id, tenant_id, dedup_key, candidate_json,
                           match_json, score_json, status
                       ) VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(tenant_id, dedup_key) DO NOTHING""",
                    (
                        opportunity_id,
                        tenant_id,
                        candidate.dedup_key,
                        _json(candidate.model_dump(mode="json")),
                        _json(row["match"]),
                        _json(row["score"]),
                        "PENDING_REVIEW",
                    ),
                )
                existing = db.execute(
                    "SELECT opportunity_id FROM opportunities WHERE tenant_id = ? AND dedup_key = ?",
                    (tenant_id, candidate.dedup_key),
                ).fetchone()
                opportunity_id = existing["opportunity_id"]
                item_id = hashlib.sha256(
                    f"{task_id}:{opportunity_id}".encode("utf-8")
                ).hexdigest()
                db.execute(
                    """INSERT OR IGNORE INTO review_items(
                           item_id, task_id, opportunity_id, status,
                           candidate_json, match_json, score_json)
                       VALUES (?, ?, ?, 'PENDING', ?, ?, ?)""",
                    (item_id, task_id, opportunity_id, _json(candidate.model_dump(mode="json")),
                     _json(row["match"]), _json(row["score"])),
                )
                for evidence in candidate.evidence:
                    db.execute(
                        """INSERT OR IGNORE INTO source_observations(
                               task_id, opportunity_id, source_url, observed_at, evidence_json)
                           VALUES (?, ?, ?, ?, ?)""",
                        (task_id, opportunity_id, str(evidence.source_url), evidence.observed_at,
                         _json(evidence.model_dump(mode="json"))),
                    )
                actual = db.execute(
                    "SELECT item_id FROM review_items WHERE task_id = ? AND opportunity_id = ?",
                    (task_id, opportunity_id),
                ).fetchone()
                item_ids.append(actual["item_id"])
            db.execute(
                "UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
                (TaskStatus.WAITING_REVIEW if item_ids else TaskStatus.COMPLETED, task_id),
            )
        return item_ids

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
            item = dict(row)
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
            if region and (candidate.get("location") or "").casefold() != region.casefold():
                continue
            if status and item["review_status"].casefold() != status.casefold():
                continue
            if risk_flag and risk_flag.casefold() not in {
                value.casefold() for value in item["score"].get("risk_flags", [])
            }:
                continue
            items.append(item)
        return items[offset : offset + limit]

    def get_review_item_task_id(self, item_id: str, tenant_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT r.task_id FROM review_items r
                   JOIN tasks t ON t.task_id = r.task_id
                   WHERE r.item_id = ? AND t.tenant_id = ?""",
                (item_id, tenant_id),
            ).fetchone()
            return row["task_id"] if row else None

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
            db.execute("BEGIN IMMEDIATE")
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
                    raise IdempotencyConflict("idempotency key was reused with a different request")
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
            if target is None or target["status"] == "MERGED" or target["merged_into_opportunity_id"]:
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
                (status, expected_version + 1, _json(result), merge_request_id, expected_version),
            )
            db.execute(
                """UPDATE review_items SET status = ?, version = version + 1,
                   decision_json = ? WHERE item_id = ? AND status = 'MERGE_DUPLICATE'""",
                ("MERGED" if decision == "confirm" else "MERGE_REJECTED", _json(result), row["source_item_id"]),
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
    ) -> dict:
        allowed = {
            ReviewDecision.APPROVED,
            ReviewDecision.REJECTED,
            ReviewDecision.NEED_MORE_DATA,
            ReviewDecision.MERGE_DUPLICATE,
        }
        if decision not in allowed:
            raise ValueError(f"unsupported decision: {decision}")
        requested_fields = sorted({value.strip() for value in (requested_fields or []) if value.strip()})
        if decision == ReviewDecision.NEED_MORE_DATA and not requested_fields:
            raise ValueError("requested_fields is required for need_more_data")
        if decision != ReviewDecision.NEED_MORE_DATA and requested_fields:
            raise ValueError("requested_fields is only valid for need_more_data")
        if decision == ReviewDecision.MERGE_DUPLICATE and not merge_target_opportunity_id:
            raise ValueError("merge_target_opportunity_id is required for merge_duplicate")
        if decision != ReviewDecision.MERGE_DUPLICATE and merge_target_opportunity_id:
            raise ValueError("merge_target_opportunity_id is only valid for merge_duplicate")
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
            db.execute("BEGIN IMMEDIATE")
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
                    raise IdempotencyConflict("idempotency key was reused with a different request")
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
                if target is None or merge_target_opportunity_id == row["opportunity_id"]:
                    raise ReviewConflict("merge target must be another opportunity in the same tenant")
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
                        "industry": candidate.get("industry") or parent_profile["industry"],
                        "regions": [candidate["location"]]
                        if candidate.get("location")
                        else parent_profile.get("regions", []),
                    }
                )
                followup_profile = TargetProfile.model_validate(parent_profile).model_dump(
                    mode="json"
                )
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
                    "INSERT INTO task_queue(task_id, status) VALUES (?, 'QUEUED')",
                    (followup_task_id,),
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
                (decision.upper(), new_version, _json(result), item_id, expected_version),
            )
            db.execute(
                """INSERT INTO review_history(item_id, idempotency_key, request_hash, decision_json)
                   VALUES (?, ?, ?, ?)""",
                (item_id, scoped_idempotency_key, request_hash, _json(result)),
            )
            db.execute(
                "UPDATE opportunities SET status = ? WHERE opportunity_id = ?",
                ("APPROVED" if decision == ReviewDecision.APPROVED else decision.upper(), row["opportunity_id"]),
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
                crm_key = hashlib.sha256(
                    f"{tenant_id}:{row['dedup_key']}:mock-crm:{payload['crm_action']}".encode("utf-8")
                ).hexdigest()
                db.execute(
                    """INSERT OR IGNORE INTO crm_commands(
                           idempotency_key, item_id, request_hash, payload_json, status
                       ) VALUES (?, ?, ?, ?, 'PENDING')""",
                    (crm_key, item_id, _hash(payload), _json(payload)),
                )
                db.execute(
                    "UPDATE opportunities SET status = 'SYNC_PENDING' WHERE opportunity_id = ?",
                    (row["opportunity_id"],),
                )

            self._refresh_task_status(db, row["task_id"])
            return result

    @staticmethod
    def _refresh_task_status(db: sqlite3.Connection, task_id: str) -> None:
        statuses = {
            row["status"]
            for row in db.execute("SELECT status FROM review_items WHERE task_id = ?", (task_id,))
        }
        command_statuses = {
            row["status"]
            for row in db.execute(
                """SELECT c.status FROM crm_commands c JOIN review_items r USING(item_id)
                   WHERE r.task_id = ?""",
                (task_id,),
            )
        }
        task = db.execute("SELECT status FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        job = db.execute("SELECT status FROM task_queue WHERE task_id = ?", (task_id,)).fetchone()
        if task and task["status"] == TaskStatus.CANCEL_REQUESTED:
            is_running = (job and job["status"] == "PROCESSING") or "PROCESSING" in command_statuses
            task_status = TaskStatus.CANCEL_REQUESTED if is_running else TaskStatus.CANCELLED
        elif task and task["status"] == TaskStatus.CANCELLED:
            task_status = TaskStatus.CANCELLED
        elif statuses & {"PENDING", "NEED_MORE_DATA", "MERGE_DUPLICATE"} or command_statuses & {"PENDING", "UNKNOWN", "PROCESSING"}:
            task_status = TaskStatus.WAITING_REVIEW
        elif command_statuses & {"FAILED", "UNKNOWN"}:
            task_status = TaskStatus.PARTIAL_COMPLETED
        else:
            task_status = TaskStatus.COMPLETED
        db.execute(
            "UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE task_id = ?",
            (task_status, task_id),
        )

    def pending_crm_commands(self, item_id: str | None = None) -> list[dict]:
        with self.connect() as db:
            query = """SELECT c.* FROM crm_commands c WHERE
                       (c.status IN ('PENDING', 'UNKNOWN')
                       OR (c.status = 'PROCESSING' AND julianday(c.lease_until) < julianday('now')))
                       AND NOT EXISTS (
                           SELECT 1 FROM review_items r JOIN tasks t USING(task_id)
                           WHERE r.item_id = c.item_id AND t.status IN (?, ?)
                       )"""
            params: tuple = (TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED)
            if item_id:
                query += " AND c.item_id = ?"
                params += (item_id,)
            query += " ORDER BY created_at"
            return [dict(row) for row in db.execute(query, params).fetchall()]

    def claim_crm_command(
        self, idempotency_key: str, worker_id: str, lease_seconds: int = 60
    ) -> bool:
        now = datetime.now(timezone.utc)
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """UPDATE crm_commands SET status = 'UNKNOWN',
                   error = 'worker lease expired; remote outcome is unknown',
                   lease_owner = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE idempotency_key = ? AND status = 'PROCESSING'
                     AND julianday(lease_until) < julianday('now')""",
                (idempotency_key,),
            )
            task = db.execute(
                """SELECT t.task_id, t.status FROM crm_commands c
                   JOIN review_items r USING(item_id) JOIN tasks t USING(task_id)
                   WHERE c.idempotency_key = ?""",
                (idempotency_key,),
            ).fetchone()
            if task is None:
                raise KeyError("CRM command not found")
            if task["status"] in {TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED}:
                self._refresh_task_status(db, task["task_id"])
                return False
            cursor = db.execute(
                """UPDATE crm_commands SET status = 'PROCESSING', lease_owner = ?,
                   lease_until = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE idempotency_key = ? AND status IN ('PENDING', 'UNKNOWN')""",
                (worker_id, lease_until, idempotency_key),
            )
            return cursor.rowcount == 1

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
            db.execute("BEGIN IMMEDIATE")
            command = db.execute(
                "SELECT item_id FROM crm_commands WHERE idempotency_key = ? AND lease_owner = ? AND status = 'PROCESSING'",
                (idempotency_key, worker_id),
            ).fetchone()
            if command is None:
                raise LeaseLost("CRM command lease is no longer owned by this worker")
            cursor = db.execute(
                """UPDATE crm_commands SET status = ?, crm_record_id = ?, error = ?,
                   lease_owner = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE idempotency_key = ? AND lease_owner = ? AND status = 'PROCESSING'""",
                (status, crm_record_id, error, idempotency_key, worker_id),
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
                    "SYNC_UNKNOWN" if outcome_unknown else "SYNC_FAILED" if error else "SYNCED",
                    idempotency_key,
                    command["item_id"],
                ),
            )
            task = db.execute(
                "SELECT task_id FROM review_items WHERE item_id = ?", (command["item_id"],)
            ).fetchone()
            self._refresh_task_status(db, task["task_id"])

    def get_crm_command(self, idempotency_key: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM crm_commands WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            return dict(row) if row else None
