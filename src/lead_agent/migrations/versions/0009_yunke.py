"""本地云客待复检批次及版本。"""

from alembic import op

from lead_agent.schema import business_schema

revision = "0009"
down_revision = "0008"


def upgrade():
    conn = op.get_bind()
    business_schema(conn.dialect.name != "sqlite").tables["pp_yunke_head"].create(
        conn, checkfirst=True
    )


def downgrade():
    raise RuntimeError("存在待复检的云客记录，不支持自动删除")
