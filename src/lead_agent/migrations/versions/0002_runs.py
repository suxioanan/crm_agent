"""为既有任务登记运行记录，旧版本没有采集的节点数据不做补造。"""

from alembic import op

from lead_agent.schema import business_schema

revision = "0002"
down_revision = "0001"


def upgrade():
    conn = op.get_bind()
    meta = business_schema(conn.dialect.name != "sqlite")
    meta.create_all(
        conn,
        tables=[
            t
            for t in meta.tables.values()
            if t.name.startswith("agent_") and t.name != "agent_write_lock"
        ],
    )
    if (
        conn.exec_driver_sql(
            "SELECT 1 FROM agent_definition WHERE agent_code='lead_discovery'"
        ).first()
        is None
    ):
        conn.exec_driver_sql(
            "INSERT INTO agent_definition VALUES ('lead_discovery','企业线索发现')"
        )
    conn.exec_driver_sql("""
        INSERT INTO agent_run(task_id,tenant_id,agent_code,execution_mode,trigger_source,operator_id,use_model,started_at)
        SELECT t.task_id,t.tenant_id,'lead_discovery','production','legacy','unknown',1,COALESCE(CAST(t.created_at AS CHAR(32)), '')
        FROM tasks t LEFT JOIN agent_run r ON r.task_id=t.task_id WHERE r.task_id IS NULL
    """)


def downgrade():
    raise RuntimeError("Restore a database backup to retain historical traces")
