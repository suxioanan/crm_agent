"""统一业务事务与 LangGraph 检查点的后端选择。"""

import hashlib
import json
import re
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Iterator

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, Connection
from sqlalchemy.pool import NullPool

from lead_agent.schema import business_schema

# Alembic 的 EnvironmentContext 使用模块级代理，同进程的初始化也需要串行。
MIGRATION_LOCK = Lock()


@dataclass(frozen=True)
class DatabaseOptions:
    """只影响业务服务的启动和连接池，工作台保留独立默认配置。"""

    # 启动时是否允许创建表和升级版本。
    auto_init: bool = True
    # 服务端业务连接池的常驻上限及临时额外连接数。
    pool_size: int = 10
    max_overflow: int = 20

    # pool_size 为零时连接池将没有上限，此处要求显式指定正数。
    def __post_init__(self):
        if self.pool_size < 1 or self.max_overflow < 0:
            raise ValueError(
                "DB_POOL_SIZE must be positive and DB_MAX_OVERFLOW non-negative"
            )


# SQLite 沿用文件路径，服务端使用解析后的连接配置，URL 默认隐藏口令。
Database = Path | str | URL


# 初始化连接池，SQLite 每次事务独占连接，保持原有跨线程行为。
def business_engine(target: Database, options: DatabaseOptions = DatabaseOptions()):
    if isinstance(target, URL):
        engine = create_engine(
            target,
            pool_pre_ping=True,
            isolation_level="READ COMMITTED",
            pool_size=options.pool_size,
            max_overflow=options.max_overflow,
        )
    else:
        path = Path(target)
        if not options.auto_init and not path.is_file():
            raise RuntimeError(
                "Missing SQLite business database. Run lead-agent db-upgrade"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            URL.create("sqlite", database=str(path)),
            poolclass=NullPool,
            connect_args={"timeout": 10},
        )

    # 新建物理连接时统一外键或时区设置。
    @event.listens_for(engine, "connect")
    def configure(connection, _record):
        with closing(connection.cursor()) as cursor:
            if engine.name == "sqlite":
                cursor.execute("PRAGMA foreign_keys = ON")
            elif engine.name == "mysql":
                cursor.execute("SET time_zone = '+00:00'")
            else:
                cursor.execute("SET TIME ZONE 'UTC'")
                connection.commit()

    return engine


# 进程间串行初始化，避免 API 和 Worker 同时对空库执行建表或检查点升级。
@contextmanager
def setup_lock(engine):
    if engine.name == "mysql":
        lock = "CONCAT('lead-agent:', LEFT(SHA2(DATABASE(), 256), 48))"
        with engine.connect() as conn:
            if conn.exec_driver_sql(f"SELECT GET_LOCK({lock}, 60)").scalar() != 1:
                raise TimeoutError("Database initialization lock timed out")
            # MySQL 命名锁跨事务保留。版本号和锁记录必须先提交，再允许另一个进程检查版本。
            conn.commit()
            try:
                with conn.begin():
                    yield conn
            finally:
                conn.exec_driver_sql(f"SELECT RELEASE_LOCK({lock})")
        return
    with engine.begin() as conn:
        if engine.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(627004354)")
        yield conn


# 数据库会话，保留仓储按列名读取结果及问号绑定参数的约定。
class Session:
    # 每个会话只在外层事务的 with 块中使用。
    def __init__(self, connection: Connection):
        # SQLAlchemy 管理提交、回滚和归还连接。
        self.connection = connection
        # 服务端和 SQLite 的时间格式、去重语法由方言决定。
        self.backend = connection.dialect.name

    # 只有参数占位符需要适配，业务值始终由底层驱动绑定。
    def execute(self, sql: str, params: tuple = ()):
        if self.backend != "sqlite":
            sql = sql.replace("?", "%s")
        result = self.connection.exec_driver_sql(sql, params)
        return result.mappings() if result.returns_rows else result

    # 保护先查后写的短事务。服务端锁固定的一行，提交或回滚自动释放，推理和网络调用在事务外。
    def lock_writes(self):
        if self.backend == "sqlite":
            self.execute("BEGIN IMMEDIATE")
        else:
            self.execute(
                "SELECT id FROM agent_write_lock WHERE id = 1 FOR UPDATE"
            ).one()

    # 仅忽略唯一键冲突，其他错误仍须回滚。列名由仓储固定指定。
    def insert_once(self, sql: str, params: tuple, key: str):
        suffix = (
            f" ON DUPLICATE KEY UPDATE {key} = {key}"
            if self.backend == "mysql"
            else " ON CONFLICT DO NOTHING"
        )
        self.execute(sql + suffix, params)

    # 长链接保留全文，服务端用链接和观测时间的摘要控制联合索引长度。
    def save_observation(self, task_id, opportunity_id, url, observed_at, evidence):
        columns = "task_id, opportunity_id, source_url, observed_at, evidence_json"
        values = (task_id, opportunity_id, url, observed_at, evidence)
        if self.backend != "sqlite":
            columns += ", observation_key"
            digest = hashlib.sha256(json.dumps([url, observed_at]).encode()).hexdigest()
            values += (digest,)
        marks = ", ".join("?" for _ in values)
        self.insert_once(
            f"INSERT INTO source_observations ({columns}) VALUES ({marks})",
            values,
            "task_id",
        )


# 不向 Alembic 配置文件写入 DSN，使用现有事务连接，也支持只有一个连接的池。
def migration_config():
    config = Config()
    config.set_main_option("script_location", "lead_agent:migrations")
    return config


# 自动模式按版本升级，手动模式仅检查，不创建版本表或执行任何 DDL。
def initialize_schema(engine, auto_init=True):
    config = migration_config()
    if auto_init:
        with MIGRATION_LOCK, setup_lock(engine) as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
    else:
        from alembic.runtime.migration import MigrationContext
        from sqlalchemy import inspect

        with engine.connect() as conn:
            revision = MigrationContext.configure(conn).get_current_revision()
            expected = ScriptDirectory.from_config(config).get_current_head()
            tables = business_schema(engine.name != "sqlite").tables
            if revision != expected or set(tables).difference(
                inspect(conn).get_table_names()
            ):
                raise RuntimeError(
                    "Business schema missing or outdated. Run lead-agent db-upgrade"
                )
            if engine.name != "sqlite":
                if not conn.exec_driver_sql(
                    "SELECT id FROM agent_write_lock WHERE id=1"
                ).first():
                    raise RuntimeError(
                        "Missing agent_write_lock row. Check 01_init.sql"
                    )


def mysql_checkpoint_factory():
    """让 LangGraph JSON_TABLE 派生列使用 checkpoint_blobs.channel 的排序规则。"""
    from langgraph.checkpoint.mysql.pymysql import PyMySQLSaver

    class CompatibleMySQLSaver(PyMySQLSaver):
        channel_collation = None

        def _select_sql(self, where: str) -> str:
            query = super()._select_sql(where)
            if not self.channel_collation:
                return query
            # MySQL 默认用服务器的 utf8mb4 排序规则创建 JSON_TABLE 列。
            # 只修改派生列，保留原表索引、数据及连接的其他比较行为。
            return query.replace(
                "channel VARCHAR(150) CHARACTER SET utf8mb4 PATH",
                f"channel VARCHAR(150) CHARACTER SET utf8mb4 COLLATE {self.channel_collation} PATH",
                1,
            )

    return CompatibleMySQLSaver


def configure_checkpoint_collation(engine, saver):
    """启动时读取一次列元数据，覆盖手工导入和自动建表两种情况。"""
    with engine.connect() as conn:
        collation = conn.exec_driver_sql(
            """SELECT COLLATION_NAME FROM information_schema.COLUMNS
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='checkpoint_blobs'
                 AND COLUMN_NAME='channel'"""
        ).scalar_one()
    if not isinstance(collation, str) or not re.fullmatch(
        r"utf8mb4_[a-zA-Z0-9_]+", collation
    ):
        raise RuntimeError("Expected utf8mb4 for checkpoint_blobs.channel")
    saver.channel_collation = collation


# 服务端使用与业务库一致的连接参数。检查点独立提交，供进程重启后恢复工作流。
@contextmanager
def open_checkpointer(
    target: Database, engine, auto_init: bool = True
) -> Iterator[BaseCheckpointSaver]:
    if isinstance(target, URL) != (engine.name != "sqlite"):
        raise ValueError("Business database and checkpoint backend must match")
    if isinstance(target, URL) and target != engine.url:
        raise ValueError("Business database and checkpoint URL must match")
    if not isinstance(target, URL):
        path = Path(target)
        if not auto_init and not path.is_file():
            raise RuntimeError("Missing SQLite checkpoints. Run lead-agent db-upgrade")
        path.parent.mkdir(parents=True, exist_ok=True)
        with SqliteSaver.from_conn_string(str(path)) as saver:
            if auto_init:
                saver.setup()
            else:
                # 阻止 SqliteSaver 在第一次读取时自动执行建表和 ALTER TABLE。
                tables = {
                    row[0]
                    for row in saver.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                columns = {
                    row[1] for row in saver.conn.execute("PRAGMA table_info(writes)")
                }
                if (
                    not {"checkpoints", "writes"}.issubset(tables)
                    or "task_path" not in columns
                ):
                    raise RuntimeError(
                        "SQLite checkpoint schema outdated. Run lead-agent db-upgrade"
                    )
                saver.is_setup = True
            yield saver
        return
    # 通过驱动直接建立专用长连接，复用 SQLAlchemy 的 URL 解码及 TLS 参数处理。
    args, kwargs = engine.dialect.create_connect_args(target)
    if engine.name == "postgresql":
        import psycopg
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row

        connection = psycopg.connect(
            *args, **kwargs, autocommit=True, prepare_threshold=0, row_factory=dict_row
        )
        factory = PostgresSaver
    else:
        import pymysql

        connection = pymysql.connect(*args, **kwargs, autocommit=True)
        factory = mysql_checkpoint_factory()
    with closing(connection):
        saver = factory(connection)
        if auto_init:
            with setup_lock(engine):
                saver.setup()
        else:
            from sqlalchemy import inspect

            with engine.connect() as conn:
                tables = {
                    "checkpoints",
                    "checkpoint_migrations",
                    "checkpoint_blobs",
                    "checkpoint_writes",
                }
                if tables.difference(inspect(conn).get_table_names()) or (
                    conn.exec_driver_sql(
                        "SELECT MAX(v) FROM checkpoint_migrations"
                    ).scalar()
                    != len(saver.MIGRATIONS) - 1
                ):
                    raise RuntimeError(
                        "Checkpoint schema missing or outdated. Run lead-agent db-upgrade"
                    )
        if engine.name == "mysql":
            configure_checkpoint_collation(engine, saver)
        yield saver
