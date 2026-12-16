"""业务库的统一表定义，SQLAlchemy 按方言生成 DDL，检查点由各自的 Saver 建表。"""

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import LONGTEXT

# 使用二进制排序规则，避免 MySQL 将仅大小写不同的租户或幂等键视为相同。
OPTIONS = dict(
    mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin", mysql_engine="InnoDB"
)
BODY = Text().with_variant(LONGTEXT(), "mysql")


# API 和 Worker 共用此定义。SQLite 保留旧版来源联合主键，服务端改用摘要避免长 URL 超出索引限制。
def baseline_schema(server: bool) -> MetaData:
    meta = MetaData()
    if server:
        Table(
            "agent_write_lock", meta, Column("id", Integer, primary_key=True), **OPTIONS
        )
    Table(
        "tasks",
        meta,
        Column("task_id", String(64), primary_key=True),
        Column("tenant_id", String(255), nullable=False),
        Column("trace_id", String(255)),
        Column("target_profile", BODY, nullable=False),
        Column("status", String(64), nullable=False),
        Column("error", BODY),
        Column("parent_task_id", String(64), ForeignKey("tasks.task_id")),
        Column(
            "parent_review_item_id",
            String(64),
            ForeignKey("review_items.item_id", use_alter=True, name="fk_parent_review"),
        ),
        Column("model_call_count", Integer, nullable=False, server_default="0"),
        Column("model_failed_calls", Integer, nullable=False, server_default="0"),
        Column("model_input_tokens", Integer, nullable=False, server_default="0"),
        Column("model_output_tokens", Integer, nullable=False, server_default="0"),
        Column(
            "model_usage_unknown_calls", Integer, nullable=False, server_default="0"
        ),
        Column("model_duration_ms", Float, nullable=False, server_default="0"),
        Column("deadline_at", String(64)),
        Column("max_execution_seconds", Integer, nullable=False, server_default="300"),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        Column("updated_at", DateTime, nullable=False, server_default=func.now()),
        **OPTIONS,
    )
    Table(
        "task_requests",
        meta,
        Column("tenant_id", String(255), nullable=False),
        Column("idempotency_key", String(255), nullable=False),
        Column("request_hash", BODY, nullable=False),
        Column("task_id", String(64), ForeignKey("tasks.task_id"), nullable=False),
        PrimaryKeyConstraint("tenant_id", "idempotency_key"),
        **OPTIONS,
    )
    Table(
        "task_queue",
        meta,
        Column("task_id", String(64), ForeignKey("tasks.task_id"), primary_key=True),
        Column("status", String(64), nullable=False),
        Column("attempts", Integer, nullable=False, server_default="0"),
        Column("available_at", String(64), nullable=False),
        Column("lease_owner", String(255)),
        Column("lease_until", String(64)),
        Column("last_error", BODY),
        Column("updated_at", DateTime, nullable=False, server_default=func.now()),
        **OPTIONS,
    )
    Table(
        "opportunities",
        meta,
        Column("opportunity_id", String(64), primary_key=True),
        Column("tenant_id", String(255), nullable=False),
        Column("dedup_key", String(255), nullable=False),
        Column("candidate_json", BODY, nullable=False),
        Column("match_json", BODY, nullable=False),
        Column("score_json", BODY, nullable=False),
        Column("status", String(64), nullable=False),
        Column("crm_record_id", BODY),
        Column(
            "merged_into_opportunity_id",
            String(64),
            ForeignKey("opportunities.opportunity_id"),
        ),
        UniqueConstraint("tenant_id", "dedup_key"),
        **OPTIONS,
    )
    Table(
        "review_items",
        meta,
        Column("item_id", String(64), primary_key=True),
        Column("task_id", String(64), ForeignKey("tasks.task_id"), nullable=False),
        Column(
            "opportunity_id",
            String(64),
            ForeignKey("opportunities.opportunity_id"),
            nullable=False,
        ),
        Column("status", String(64), nullable=False),
        Column("version", Integer, nullable=False, server_default="0"),
        Column("decision_json", BODY),
        Column("candidate_json", BODY),
        Column("match_json", BODY),
        Column("score_json", BODY),
        UniqueConstraint("task_id", "opportunity_id"),
        **OPTIONS,
    )
    Table(
        "source_observations",
        meta,
        Column("task_id", String(64), ForeignKey("tasks.task_id"), nullable=False),
        Column(
            "opportunity_id",
            String(64),
            ForeignKey("opportunities.opportunity_id"),
            nullable=False,
        ),
        Column("source_url", BODY, nullable=False),
        Column("observed_at", BODY, nullable=False),
        Column("evidence_json", BODY, nullable=False),
        *(
            [
                Column("observation_key", String(64), nullable=False),
                PrimaryKeyConstraint("task_id", "opportunity_id", "observation_key"),
            ]
            if server
            else [
                PrimaryKeyConstraint(
                    "task_id", "opportunity_id", "source_url", "observed_at"
                )
            ]
        ),
        **OPTIONS,
    )
    Table(
        "extraction_results",
        meta,
        Column("task_id", String(64), ForeignKey("tasks.task_id"), nullable=False),
        Column("candidate_key", String(255), nullable=False),
        Column("source_hash", BODY, nullable=False),
        Column("facts_json", BODY, nullable=False),
        PrimaryKeyConstraint("task_id", "candidate_key"),
        **OPTIONS,
    )
    Table(
        "review_history",
        meta,
        Column("history_id", Integer, primary_key=True),
        Column(
            "item_id", String(64), ForeignKey("review_items.item_id"), nullable=False
        ),
        Column("idempotency_key", String(255), nullable=False, unique=True),
        Column("request_hash", BODY, nullable=False),
        Column("decision_json", BODY, nullable=False),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        **OPTIONS,
    )
    Table(
        "crm_commands",
        meta,
        Column("idempotency_key", String(255), primary_key=True),
        Column(
            "item_id", String(64), ForeignKey("review_items.item_id"), nullable=False
        ),
        Column("request_hash", BODY, nullable=False),
        Column("payload_json", BODY, nullable=False),
        Column("status", String(64), nullable=False),
        Column("crm_record_id", BODY),
        Column("error", BODY),
        Column("lease_owner", String(255)),
        Column("lease_until", String(64)),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        Column("updated_at", DateTime, nullable=False, server_default=func.now()),
        **OPTIONS,
    )
    Table(
        "followup_requests",
        meta,
        Column(
            "item_id", String(64), ForeignKey("review_items.item_id"), primary_key=True
        ),
        Column(
            "followup_task_id",
            String(64),
            ForeignKey("tasks.task_id"),
            nullable=False,
            unique=True,
        ),
        Column("requested_fields", BODY, nullable=False),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        **OPTIONS,
    )
    Table(
        "merge_requests",
        meta,
        Column("merge_request_id", String(64), primary_key=True),
        Column("tenant_id", String(255), nullable=False),
        Column(
            "source_item_id",
            String(64),
            ForeignKey("review_items.item_id"),
            nullable=False,
            unique=True,
        ),
        Column(
            "source_opportunity_id",
            String(64),
            ForeignKey("opportunities.opportunity_id"),
            nullable=False,
        ),
        Column(
            "target_opportunity_id",
            String(64),
            ForeignKey("opportunities.opportunity_id"),
            nullable=False,
        ),
        Column("status", String(64), nullable=False),
        Column("version", Integer, nullable=False, server_default="0"),
        Column("decision_json", BODY),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        Column("updated_at", DateTime, nullable=False, server_default=func.now()),
        **OPTIONS,
    )
    Table(
        "merge_request_history",
        meta,
        Column("history_id", Integer, primary_key=True),
        Column(
            "merge_request_id",
            String(64),
            ForeignKey("merge_requests.merge_request_id"),
            nullable=False,
        ),
        Column("idempotency_key", String(255), nullable=False, unique=True),
        Column("request_hash", BODY, nullable=False),
        Column("decision_json", BODY, nullable=False),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        **OPTIONS,
    )
    return meta


# 0002 独立保存运行元数据、节点执行和模型调用。任务表仍是当前业务状态的唯一来源。
def add_run_tables(meta: MetaData) -> None:
    Table(
        "agent_definition",
        meta,
        Column("agent_code", String(64), primary_key=True),
        Column("title", String(128), nullable=False),
        **OPTIONS,
    )
    Table(
        "agent_prompt_version",
        meta,
        Column("prompt_hash", String(64), primary_key=True),
        Column("template", BODY, nullable=False),
        **OPTIONS,
    )
    Table(
        "agent_run",
        meta,
        Column("task_id", String(64), ForeignKey("tasks.task_id"), primary_key=True),
        Column("tenant_id", String(255), nullable=False, index=True),
        Column(
            "agent_code",
            String(64),
            ForeignKey("agent_definition.agent_code"),
            nullable=False,
        ),
        Column("execution_mode", String(24), nullable=False),
        Column("trigger_source", String(32), nullable=False),
        Column("operator_id", String(255), nullable=False),
        Column("use_model", Integer, nullable=False),
        Column("resume_kind", String(20)),
        Column("started_at", String(64), nullable=False),
        **OPTIONS,
    )
    Table(
        "agent_node_run",
        meta,
        Column("node_run_id", String(64), primary_key=True),
        Column(
            "task_id",
            String(64),
            ForeignKey("agent_run.task_id"),
            nullable=False,
            index=True,
        ),
        Column("node_name", String(100), nullable=False),
        Column("status", String(20), nullable=False),
        Column("duration_ms", Float),
        Column("started_at", String(64), nullable=False),
        **OPTIONS,
    )
    Table(
        "agent_model_call",
        meta,
        Column("id", Integer, primary_key=True),
        Column(
            "node_run_id",
            String(64),
            ForeignKey("agent_node_run.node_run_id"),
            nullable=False,
            index=True,
        ),
        Column(
            "prompt_hash",
            String(64),
            ForeignKey("agent_prompt_version.prompt_hash"),
            nullable=False,
        ),
        Column("model_name", String(255), nullable=False),
        Column("input_tokens", Integer),
        Column("output_tokens", Integer),
        Column("duration_ms", Float),
        Column("detail", BODY, nullable=False),
        **OPTIONS,
    )
    Table(
        "agent_run_event",
        meta,
        Column("id", Integer, primary_key=True),
        Column(
            "task_id",
            String(64),
            ForeignKey("agent_run.task_id"),
            nullable=False,
            index=True,
        ),
        Column("node_run_id", String(64)),
        Column("created", String(64), nullable=False),
        Column("payload", BODY, nullable=False),
        **OPTIONS,
    )


# 每个租户分别保存草稿和已发布的定义。测试任务也会复制当时的完整草稿。
def add_workflow_tables(meta):
    Table(
        "workflow_version",
        meta,
        Column("tenant_id", String(255), primary_key=True),
        Column("agent_code", String(64), primary_key=True),
        Column("version", Integer, primary_key=True),
        Column("revision", String(64), nullable=False),
        Column("definition", BODY, nullable=False),
        Column("created_at", String(64), nullable=False),
        **OPTIONS,
    )
    Table(
        "workflow_snapshot",
        meta,
        Column(
            "task_id", String(64), ForeignKey("agent_run.task_id"), primary_key=True
        ),
        Column("version", Integer, nullable=False),
        Column("definition", BODY, nullable=False),
        **OPTIONS,
    )


# 基线保持不变，新增业务表在对应版本中显式升级。
def business_schema(server: bool) -> MetaData:
    meta = baseline_schema(server)
    add_run_tables(meta)
    add_workflow_tables(meta)
    Table(
        "studio_job",
        meta,
        Column("id", String(64), primary_key=True),
        Column("tenant_id", String(255), nullable=False, index=True),
        Column("flow_id", String(64), nullable=False),
        Column("version", Integer, nullable=False),
        Column("title", String(100), nullable=False),
        Column("status", String(32), nullable=False, index=True),
        Column("created", String(64), nullable=False),
        Column("updated", String(64), nullable=False),
        Column("payload", BODY, nullable=False),
        **OPTIONS,
    )
    Table(
        "studio_asset",
        meta,
        Column("tenant_id", String(255), primary_key=True),
        Column("asset_id", String(64), primary_key=True),
        Column("version", Integer, primary_key=True),
        Column("kind", String(20), nullable=False),
        Column("title", String(100), nullable=False),
        Column("body", BODY, nullable=False),
        Column("created", String(64), nullable=False),
        **OPTIONS,
    )
    Table(
        "studio_usage",
        meta,
        Column("id", String(64), primary_key=True),
        Column("tenant_id", String(255), nullable=False, index=True),
        Column("job_id", String(64), nullable=False, index=True),
        Column("node", String(400), nullable=False),
        Column("model", String(150), nullable=False),
        Column("input_tokens", Integer),
        Column("output_tokens", Integer),
        Column("cost", Float),
        Column("duration_ms", Float),
        Column("status", String(24), nullable=False),
        Column("created", String(64), nullable=False),
        **OPTIONS,
    )
    Table(
        "studio_step",
        meta,
        Column("job_id", String(64), ForeignKey("studio_job.id"), primary_key=True),
        Column("seq", Integer, primary_key=True),
        Column("detail", BODY, nullable=False),
        **OPTIONS,
    )
    Table(
        "studio_evaluation",
        meta,
        Column("job_id", String(64), ForeignKey("studio_job.id"), primary_key=True),
        Column("tenant_id", String(255), nullable=False),
        Column("created", String(64), nullable=False),
        Column("detail", BODY, nullable=False),
        **OPTIONS,
    )
    Table(
        "pp_yunke_head",
        meta,
        Column("tenant_id", String(255), primary_key=True),
        Column("opportunity_id", String(36), primary_key=True),
        Column("revision", Integer, nullable=False),
        Column("job_id", String(64), nullable=False),
        Column("body", BODY, nullable=False),
        **OPTIONS,
    )
    Table(
        "pp_cycle_event",
        meta,
        Column("tenant_id", String(255), primary_key=True),
        Column("opportunity_id", String(36), primary_key=True),
        Column("revision", Integer, primary_key=True),
        Column("job_id", String(64), nullable=False),
        Column("created", String(40), nullable=False),
        Column("summary", BODY, nullable=False),
        Column("body", BODY, nullable=False),
        **OPTIONS,
    )
    profiles = Table(
        "pp_role_event",
        meta,
        Column("tenant_id", String(255), primary_key=True),
        Column("profile_id", String(64), primary_key=True),
        Column("revision", Integer, primary_key=True),
        Column("opportunity_id", String(36), nullable=False),
        Column("customer_id", String(36), nullable=False),
        Column("created", String(40), nullable=False),
        Column("body", BODY, nullable=False),
        **OPTIONS,
    )
    Index("ix_pp_role_op", profiles.c.tenant_id, profiles.c.opportunity_id)
    Index("ix_pp_role_customer", profiles.c.tenant_id, profiles.c.customer_id)
    for table, cols in [
        ("studio_job", ("status", "created", "id")),
        ("studio_job", ("status", "updated")),
        ("studio_job", ("tenant_id", "created")),
        ("studio_evaluation", ("tenant_id", "created")),
        ("studio_usage", ("tenant_id", "created")),
        ("task_queue", ("status", "available_at", "task_id")),
        ("crm_commands", ("status", "lease_until", "created_at")),
    ]:
        Index(
            "ix_perf_" + table + "_" + cols[-1],
            *(meta.tables[table].c[k] for k in cols),
        )
    return meta
