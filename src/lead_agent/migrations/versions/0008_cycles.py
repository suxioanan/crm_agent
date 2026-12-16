"""本地商机联系人周期档案及追加式变更记录。"""

from alembic import op

from lead_agent.schema import business_schema

revision = "0008"
down_revision = "0007"


def upgrade():
    conn = op.get_bind()
    business_schema(conn.dialect.name != "sqlite").tables["pp_cycle_event"].create(
        conn, checkfirst=True
    )


def downgrade():
    raise RuntimeError("周期记录包含人工核实依据，不支持自动删除")
