"""建立线索业务基线，兼容迁移前已创建的 SQLite 数据文件。"""

from alembic import op
from sqlalchemy import inspect

from lead_agent.schema import baseline_schema

revision = "0001"
down_revision = None


# 原有 SQLite 项目缺少的字段按需补齐，只添加列，不清空或重建已有数据。
def upgrade_legacy_sqlite(db):
    task_columns = {
        row._mapping["name"] for row in db.exec_driver_sql("PRAGMA table_info(tasks)")
    }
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
            db.exec_driver_sql(f"ALTER TABLE tasks ADD COLUMN {name} {declaration}")
    review_columns = {
        row._mapping["name"]
        for row in db.exec_driver_sql("PRAGMA table_info(review_items)")
    }
    for name in ("candidate_json", "match_json", "score_json"):
        if name not in review_columns:
            db.exec_driver_sql(f"ALTER TABLE review_items ADD COLUMN {name} TEXT")
    opportunity_columns = {
        row._mapping["name"]
        for row in db.exec_driver_sql("PRAGMA table_info(opportunities)")
    }
    if "merged_into_opportunity_id" not in opportunity_columns:
        db.exec_driver_sql(
            "ALTER TABLE opportunities ADD COLUMN merged_into_opportunity_id TEXT"
        )
    crm_columns = {
        row._mapping["name"]
        for row in db.exec_driver_sql("PRAGMA table_info(crm_commands)")
    }
    if "lease_owner" not in crm_columns:
        db.exec_driver_sql("ALTER TABLE crm_commands ADD COLUMN lease_owner TEXT")
    if "lease_until" not in crm_columns:
        db.exec_driver_sql("ALTER TABLE crm_commands ADD COLUMN lease_until TEXT")


# 空库创建完整基线。已有表逐列核对，避免将不兼容的数据库标为已升级。
def upgrade():
    db = op.get_bind()
    server = db.dialect.name != "sqlite"
    meta = baseline_schema(server)
    meta.create_all(db)
    if not server:
        upgrade_legacy_sqlite(db)
    else:
        if (
            db.exec_driver_sql("SELECT id FROM agent_write_lock WHERE id=1").first()
            is None
        ):
            db.exec_driver_sql("INSERT INTO agent_write_lock(id) VALUES (1)")
    inspector = inspect(db)
    for table in meta.tables.values():
        missing = set(table.columns.keys()) - {
            c["name"] for c in inspector.get_columns(table.name)
        }
        if missing:
            raise RuntimeError(f"Missing columns on {table.name}: {sorted(missing)}")


# 基线可能接管既有生产表，禁止以降级方式删除历史记录。
def downgrade():
    raise RuntimeError("Restore a verified database backup to revert the baseline")
