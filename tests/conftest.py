from __future__ import annotations

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from lead_agent.repository import AgentRepository
from lead_agent.service import AgentService


@pytest.fixture
def agent(tmp_path):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        yield AgentService(repository, saver)


@pytest.fixture
def profile():
    return {
        "industry": ["制造业", "物流"],
        "regions": ["上海", "江苏"],
        "excluded_industries": [],
        "required_fields": ["company_name", "source_url"],
    }
