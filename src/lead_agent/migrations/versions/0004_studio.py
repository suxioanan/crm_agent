"""通用工作流作业，定义继续使用租户版本表。"""

from alembic import op

from lead_agent.schema import business_schema

revision = "0004"
down_revision = "0003"


def upgrade():
    conn = op.get_bind()
    business_schema(conn.dialect.name != "sqlite").tables["studio_job"].create(
        conn, checkfirst=True
    )


def downgrade():
    raise RuntimeError("Restore a backup to retain job history")
