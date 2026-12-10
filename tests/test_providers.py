from __future__ import annotations

import pytest
from langchain_core.tools import BaseTool
from pydantic import ValidationError

from lead_agent.crm import FakeCrmAdapter
from lead_agent.models import LeadCandidate, TargetProfile
from lead_agent.providers import FixtureCandidateSource
from lead_agent.settings import RuntimeSettings
from lead_agent.tools import create_candidate_search_tool


def test_candidate_source_contract_returns_schema_valid_candidates(profile):
    source = FixtureCandidateSource()

    results = source.search(TargetProfile.model_validate(profile), max_results=1)

    assert len(results) == 1
    candidate = LeadCandidate.model_validate(results[0])
    assert candidate.evidence[0].source_url.host == candidate.domain


def test_candidate_source_is_exposed_as_validated_langchain_tool(profile):
    source = FixtureCandidateSource()
    tool = create_candidate_search_tool(source)

    results = tool.invoke({"target_profile": profile, "max_results": 1})

    assert isinstance(tool, BaseTool)
    assert tool.name == "candidate_search"
    assert len(results) == 1
    with pytest.raises(ValidationError):
        tool.invoke({"target_profile": profile, "max_results": 51})


def test_fake_crm_contract_is_idempotent():
    crm = FakeCrmAdapter()
    payload = {"company_name": "Example Co"}

    first = crm.upsert(idempotency_key="provider-key", candidate=payload)
    replay = crm.upsert(idempotency_key="provider-key", candidate=payload)

    assert replay == first


def test_runtime_settings_read_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAD_AGENT_DB_PATH", str(tmp_path / "business.sqlite"))
    monkeypatch.setenv("LEAD_AGENT_CHECKPOINT_PATH", str(tmp_path / "graph.sqlite"))
    monkeypatch.setenv("LEAD_AGENT_HOST", "0.0.0.0")
    monkeypatch.setenv("LEAD_AGENT_PORT", "8123")
    monkeypatch.setenv("LEAD_AGENT_WORKER_POLL_SECONDS", "0.5")
    monkeypatch.setenv("LEAD_AGENT_LLM_EXTRACTION_ENABLED", "true")

    settings = RuntimeSettings.from_env()

    assert settings.db_path == tmp_path / "business.sqlite"
    assert settings.checkpoint_path == tmp_path / "graph.sqlite"
    assert settings.host == "0.0.0.0"
    assert settings.port == 8123
    assert settings.worker_poll_seconds == 0.5
    assert settings.llm_extraction_enabled is True
