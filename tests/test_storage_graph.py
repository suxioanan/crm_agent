"""本地默认跑 SQLite。显式设置测试连接串时在独立、可丢弃的空库上做相同验证。"""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from typer.testing import CliRunner

from lead_agent.api import create_app
from lead_agent.cli import app
from lead_agent.database import open_checkpointer
from lead_agent.repository import AgentRepository
from lead_agent.service import AgentService
from lead_agent.settings import RuntimeSettings
from lead_agent.studio import build_studio_graph


# 连接串及显式类型应指向同一种数据库，配置对象不打印口令。
@pytest.mark.parametrize(("kind", "scheme", "driver"), [
    ("pgsql", "postgresql", "postgresql+psycopg"),
    ("postgresql", "pgsql", "postgresql+psycopg"),
    ("mysql", "mysql", "mysql+pymysql"),
])
def test_backend_selection(monkeypatch, kind, scheme, driver):
    monkeypatch.setenv("LEAD_AGENT_DB_TYPE", kind)
    monkeypatch.setenv("LEAD_AGENT_DATABASE_URL", f"{scheme}://u:secret%40word@localhost/db")
    settings = RuntimeSettings.from_env()
    db, checkpoint = settings.storage()
    assert db == checkpoint and db.drivername == driver
    assert db.password == "secret@word" and "secret" not in repr(settings)
    with pytest.raises(ValueError):
        settings.storage(Path("override.db"))


# 缺配置、混用后端、拼写错误都不能静默切换到 SQLite。
@pytest.mark.parametrize(("kind", "url"), [
    ("mysql", ""), ("pgsql", "mysql://u@localhost/db"), ("other", ""),
    ("sqlite", "postgresql://u@localhost/db"), ("mysql", "mysql://u@localhost"),
])
def test_invalid_database_config(monkeypatch, kind, url):
    monkeypatch.setenv("LEAD_AGENT_DB_TYPE", kind)
    monkeypatch.setenv("LEAD_AGENT_DATABASE_URL", url)
    with pytest.raises(ValueError):
        RuntimeSettings.from_env()


# 从 API 入队，两个独立 Worker 竞争同一任务，关闭连接后重新打开检查点并提交审核。
def test_database_round_trip(tmp_path, monkeypatch, profile):
    url = os.getenv("LEAD_AGENT_TEST_DATABASE_URL", "")
    monkeypatch.setenv("LEAD_AGENT_DB_TYPE", "" if url else "sqlite")
    monkeypatch.setenv("LEAD_AGENT_DATABASE_URL", url)
    monkeypatch.setenv("LEAD_AGENT_DB_PATH", str(tmp_path / "tasks.sqlite"))
    monkeypatch.setenv("LEAD_AGENT_CHECKPOINT_PATH", str(tmp_path / "checkpoints.sqlite"))
    db, checkpoint = RuntimeSettings.from_env().storage()
    tenant, key = str(uuid4()), str(uuid4())
    with TestClient(create_app()) as client:
        body = {"tenant_id": tenant, "target_profile": profile}
        headers = {"Idempotency-Key": key}
        response = client.post("/internal/lead-agent/tasks", json=body, headers=headers)
        assert response.status_code == 202
        task = response.json()["task_id"]
        replay = client.post("/internal/lead-agent/tasks", json=body, headers=headers)
        assert replay.json()["created"] is False

    # 模拟独立进程启动，每个消费者拥有自己的连接和检查点保存器。
    def consume():
        repo = AgentRepository(db)
        try:
            with open_checkpointer(checkpoint, repo.engine) as saver:
                return AgentService(repo, saver).run_next_task()
        finally:
            repo.engine.dispose()

    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(consume) for _ in range(2)]
        results = [job.result() for job in jobs]
    assert results.count(None) == 1
    done = next(r for r in results if r)
    assert done["task_id"] == task and done["status"] == "WAITING_REVIEW"
    json.dumps(done)
    with TestClient(create_app(db, checkpoint)) as client:
        service = client.app.state.agent
        config = {"configurable": {"thread_id": task}}
        assert service.graph.get_state(config).next == ("human_review",)
        items = service.list_review_items(task, tenant)
        assert len(items) == 2
        for item in items:
            service.submit_review(
                tenant_id=tenant, item_id=item["item_id"], decision="approved", reviewer_id="test",
                expected_version=0, comment=None, crm_action="create_or_update", idempotency_key=str(uuid4()),
            )
        assert service.graph.get_state(config).values["review_complete"]
        assert service.drain_crm_commands() == 2
        assert service.get_task(task, tenant)["status"] == "COMPLETED"

        # 模拟审核事务已提交、服务在发送恢复命令前中断。只能用任务 ID 手动恢复。
        second = service.create_task(tenant, profile)["task_id"]
        with pytest.raises(ValueError, match="waiting"):
            service.resume_task(second, tenant)
        for item in service.list_review_items(second, tenant):
            service.repository.submit_review(
                tenant_id=tenant, item_id=item["item_id"], decision="rejected", reviewer_id="test",
                expected_version=0, comment=None, crm_action=None, idempotency_key=str(uuid4()),
            )
        service.resume_task(second, tenant)
        assert service.graph.get_state({"configurable": {"thread_id": second}}).values["review_complete"]
        assert service.repository.start_model_call(second, 1)
        service.repository.save_extraction_result(second, "demo", "digest", {"name": "示例"})
        assert service.repository.get_extraction_result(second, "demo", "digest") == {"name": "示例"}


# 导出时不使用已配置的业务库，检查各正常边和提前结束边均已生成。
def test_export_graph(tmp_path, monkeypatch):
    monkeypatch.setenv("LEAD_AGENT_DATABASE_URL", "invalid")
    output = tmp_path / "diagram.mmd"
    result = CliRunner().invoke(app, ["graph", "-o", str(output)])
    assert result.exit_code == 0, result.output
    page = tmp_path / "graph.html"
    assert CliRunner().invoke(app, ["graph", "-o", str(page)]).exit_code == 0
    assert page.read_text(encoding="utf-8").count("<section>") == 7
    text = output.read_text(encoding="utf-8")
    nodes = ["validate_input", "search", "extract", "match_profile", "score",
             "persist_review_items", "human_review"]
    assert "__start__ --> validate_input" in text and "human_review --> __end__" in text
    for first, second in zip(nodes, nodes[1:]):
        assert f"{first} -.-> {second}" in text and f"{first} -.-> __end__" in text


# 模拟开发服务器注入的检查点，验证独立样本流程、断点恢复以及空结果分支。
def test_studio_isolated_sample(tmp_path, profile):
    graph = build_studio_graph(tmp_path / "studio.sqlite")
    assert graph.checkpointer is None
    graph.checkpointer = InMemorySaver()
    config = {"configurable": {"thread_id": "studio-test"}}
    sample = graph.invoke({"target_profile": profile}, config)
    assert len(sample["review_item_ids"]) == 2 and sample["__interrupt__"]
    assert graph.invoke(Command(resume={"review_complete": True}), config)["review_complete"]
    empty = graph.invoke({"target_profile": {"industry": ["不匹配"]}}, config)
    assert empty["task_id"] != sample["task_id"]
    assert not empty["review_item_ids"] and empty["status"] == "COMPLETED"
