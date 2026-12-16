"""增加租户流程版本与运行快照，已有运行继续按内置 V1 解释。"""

from alembic import op

from lead_agent.schema import business_schema

revision = "0003"
down_revision = "0002"


def upgrade():
    conn = op.get_bind()
    meta = business_schema(conn.dialect.name != "sqlite")
    meta.create_all(
        conn,
        tables=[
            meta.tables[name] for name in ("workflow_version", "workflow_snapshot")
        ],
    )


def downgrade():
    raise RuntimeError("Restore a backup to avoid discarding workflow definitions")
