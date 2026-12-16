"""工作流资源版本与模型用量台账。"""

from alembic import op

from lead_agent.schema import business_schema

revision = "0005"
down_revision = "0004"


def upgrade():
    conn = op.get_bind()
    meta = business_schema(conn.dialect.name != "sqlite")
    for key in ("studio_asset", "studio_usage"):
        meta.tables[key].create(conn, checkfirst=True)


def downgrade():
    raise RuntimeError("Restore a backup to preserve model usage and resource versions")
