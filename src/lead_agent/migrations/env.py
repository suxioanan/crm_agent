"""程序启动时复用业务事务，命令行执行时读取与 API 一致的数据库配置。"""

from alembic import context

from lead_agent.database import business_engine, setup_lock
from lead_agent.schema import business_schema
from lead_agent.settings import RuntimeSettings


# 为当前方言提供目标表结构，调试库和 LangGraph 的表不参与自动差异比较。
def migrate(conn):
    metadata = business_schema(conn.dialect.name != "sqlite")
    context.configure(
        connection=conn,
        target_metadata=metadata,
        include_name=lambda name, kind, parents: (
            kind != "table" or name in metadata.tables
        ),
    )
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if connection is not None:
    migrate(connection)
else:
    settings = RuntimeSettings.from_env()
    engine = business_engine(settings.storage()[0])
    try:
        with setup_lock(engine) as conn:
            migrate(conn)
    finally:
        engine.dispose()
