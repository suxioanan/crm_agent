"""本地商机联系人角色档案及追加式变更记录。"""

from alembic import op

from lead_agent.schema import business_schema

revision = "0007"
down_revision = "0006"


def upgrade():
    conn = op.get_bind()
    business_schema(conn.dialect.name != "sqlite").tables["pp_role_event"].create(
        conn, checkfirst=True
    )


def downgrade():
    raise RuntimeError("角色记录包含人工核实依据，不支持自动删除")
