from __future__ import annotations

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from lead_agent.repository import AgentRepository
from lead_agent.service import AgentService


# 类似每个 JUnit 用例的初始化与清理。使用临时业务库，yield 后退出检查点连接上下文。
@pytest.fixture
def agent(tmp_path):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        yield AgentService(repository, saver)


# 多个用例共享的画像模板，每次调用创建独立字典，防止用例间相互影响。
@pytest.fixture
def profile():
    return {
        "industry": ["制造业", "物流"],
        "regions": ["上海", "江苏"],
        "excluded_industries": [],
        "required_fields": ["company_name", "source_url"],
    }


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from lead_agent.settings import RuntimeSettings

    for k, v in dict(
        IS_MOCK="false",
        LEAD_AGENT_RUN_TENANT="company-a",
        LEAD_AGENT_RUN_TOKEN="t" * 40,
        DB_TYPE="sqlite",
        DB_AUTO_INIT="true",
        LEAD_AGENT_LLM_EXTRACTION_ENABLED="true",
        LEAD_AGENT_RUN_DB_PATH=str(tmp_path / "runs.sqlite"),
        PPVVCC_YUNKE_INBOX="do-not-read",
    ).items():
        monkeypatch.setenv(k, v)
    return RuntimeSettings.from_env()
