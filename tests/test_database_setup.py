"""本地验证手工初始化、自动升级及旧配置兼容性，无需连接真实业务数据库。"""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from lead_agent.api import create_app
from lead_agent.cli import app
from lead_agent.settings import RuntimeSettings

SQL = Path(__file__).resolve().parents[1] / "sql"


@pytest.fixture
def files(tmp_path, monkeypatch):
    # 用例仅访问临时 SQLite 文件，防止本机配置干扰。
    db = tmp_path / "business.sqlite"
    cp = tmp_path / "checkpoints.sqlite"
    monkeypatch.setenv("DB_TYPE", "sqlite")
    monkeypatch.setenv("LEAD_AGENT_DATABASE_URL", "")
    monkeypatch.setenv("LEAD_AGENT_DB_PATH", str(db))
    monkeypatch.setenv("LEAD_AGENT_CHECKPOINT_PATH", str(cp))
    monkeypatch.setenv("DB_AUTO_INIT", "false")
    return db, cp


# 分项密码保留所有 URL 特殊字符，配置表示隐藏明文。
@pytest.mark.parametrize(("kind", "port"), [("mysql", 3306), ("pgsql", 5432)])
def test_split_password(tmp_path, monkeypatch, kind, port):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LEAD_AGENT_DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_TYPE", kind)
    monkeypatch.setenv("DB_HOST", "localhost")
    monkeypatch.setenv("DB_NAME", "agent")
    monkeypatch.setenv("DB_USERNAME", "agent_user")
    monkeypatch.setenv("DB_PORT", "")
    monkeypatch.delenv("DB_PASSWORD", raising=False)
    secret = "demo @#:/%${KEEP_THIS}"
    Path(".env.local").write_text(f"DB_PASSWORD='{secret}'\n", encoding="utf-8")
    settings = RuntimeSettings.from_env()
    assert settings.database_url.password == secret
    assert settings.database_url.port == port
    assert secret not in repr(settings)


# 非法配置应在启动前被拦截，避免把拼写错误误判为允许建表。
@pytest.mark.parametrize(
    ("key", "value"),
    [("DB_AUTO_INIT", "typo"), ("DB_POOL_SIZE", "0"), ("DB_MAX_OVERFLOW", "-1")],
)
def test_bad_options(files, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        RuntimeSettings.from_env()


# 手动模式不创建空文件。显式升级可多次执行，不改变已存储的任务和检查点。
def test_explicit_upgrade_and_reopen(files):
    db, cp = files
    with pytest.raises(RuntimeError, match="db-upgrade"):
        create_app()
    assert not db.exists() and not cp.exists()
    runner = CliRunner()
    assert runner.invoke(app, ["db-upgrade"]).exit_code == 0
    with TestClient(create_app()) as client:
        service = client.app.state.agent
        task = service.create_task("test", {"industry": ["制造业"]})
    assert runner.invoke(app, ["db-upgrade"]).exit_code == 0
    with TestClient(create_app()) as client:
        service = client.app.state.agent
        assert len(service.list_review_items(task["task_id"], "test")) == 1
        config = {"configurable": {"thread_id": task["task_id"]}}
        assert service.graph.get_state(config).next == ("human_review",)


# 业务脚本与检查点脚本分别导入不同 SQLite 文件，关闭启动 DDL 后仍可以完成写入。
def test_manual_sql(files):
    for path, name in zip(files, ["01_init.sql", "02_checkpoint.sql"], strict=True):
        with sqlite3.connect(path) as conn:
            conn.executescript((SQL / "sqlite" / name).read_text(encoding="utf-8"))
    with TestClient(create_app()) as client:
        svc = client.app.state.agent
        task = svc.create_task("test", {"industry": ["物流"]})
        assert task["status"] == "WAITING_REVIEW"


# 旧库没有版本号、缺少字段时保留原记录并添加兼容列。
def test_existing_sqlite_upgrade(files, monkeypatch):
    db, _ = files
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE tasks (task_id TEXT PRIMARY KEY, tenant_id TEXT, status TEXT,
        target_profile TEXT, error TEXT, created_at TEXT, updated_at TEXT);
        INSERT INTO tasks(task_id, tenant_id, status, target_profile)
        VALUES ('legacy', 'tenant', 'COMPLETED', '{}');
        """)
    monkeypatch.setenv("DB_AUTO_INIT", "true")
    with TestClient(create_app()) as client:
        task = client.app.state.agent.get_task("legacy", "tenant")
        assert task["max_execution_seconds"] == 300
        assert task["status"] == "COMPLETED"
        with client.app.state.agent.repository.connect() as db_conn:
            run = db_conn.execute(
                "SELECT * FROM agent_run WHERE task_id='legacy'"
            ).one()
            assert run["trigger_source"] == "legacy"
            assert run["tenant_id"] == "tenant"
            assert (
                db_conn.execute("SELECT version_num FROM alembic_version").one()[
                    "version_num"
                ]
                == "0006"
            )


@pytest.mark.parametrize(
    "collation", ["utf8mb4_unicode_ci", "utf8mb4_0900_ai_ci", "utf8mb4_bin"]
)
def test_mysql_checkpoint_json_table_collation(collation):
    """用实际依赖生成 SQL，防止升级后模板变动使排序规则修正静默失效。"""
    from lead_agent.database import mysql_checkpoint_factory
    from langgraph.checkpoint.mysql.pymysql import PyMySQLSaver

    saver = mysql_checkpoint_factory()(object())
    saver.channel_collation = collation
    query = saver._select_sql("WHERE thread_id = %s")
    assert f"CHARACTER SET utf8mb4 COLLATE {collation} PATH" in query
    assert query.count("WHERE thread_id = %s") == 2
    assert "COLLATE" not in PyMySQLSaver._select_sql("")
