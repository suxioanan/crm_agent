from __future__ import annotations

import pytest
from langchain_core.tools import BaseTool
from pydantic import ValidationError

from lead_agent.crm import FakeCrmAdapter
from lead_agent.models import LeadCandidate, TargetProfile
from lead_agent.providers import FixtureCandidateSource
from lead_agent.settings import RuntimeSettings
from lead_agent.tools import create_candidate_search_tool


# 验证样本源返回的数据可解析成业务候选对象。
def test_candidate_source_contract_returns_schema_valid_candidates(profile):
    source = FixtureCandidateSource()

    results = source.search(TargetProfile.model_validate(profile), max_results=1)

    assert len(results) == 1
    candidate = LeadCandidate.model_validate(results[0])
    assert candidate.evidence[0].source_url.host == candidate.domain


# 验证企业身份与来源链接经过规范化，避免格式差异影响去重。
def test_candidate_normalizes_identity_and_evidence_urls():
    source = dict(FixtureCandidateSource().candidates[0])
    source["domain"] = "WWW.SMART-FACTORY.EXAMPLE."
    source["website"] = "HTTPS://WWW.SMART-FACTORY.EXAMPLE:443/#fragment"
    source["evidence"] = [{
        **source["evidence"][0],
        "source_url": "HTTPS://WWW.SMART-FACTORY.EXAMPLE:443/jobs/1#fragment",
    }]

    normalized = LeadCandidate.model_validate(source)
    assert normalized.dedup_key == "smart-factory.example"
    assert str(normalized.website) == "https://www.smart-factory.example/"
    assert str(normalized.evidence[0].source_url) == "https://www.smart-factory.example/jobs/1"
    with pytest.raises(ValidationError, match="domain must match website host"):
        LeadCandidate.model_validate({**source, "domain": "unrelated.example"})


# 验证搜索工具通过输入模型校验参数后再调用数据源。
def test_candidate_source_is_exposed_as_validated_langchain_tool(profile):
    source = FixtureCandidateSource()
    tool = create_candidate_search_tool(source)

    results = tool.invoke({"target_profile": profile, "max_results": 1})

    assert isinstance(tool, BaseTool)
    assert tool.name == "candidate_search"
    assert len(results) == 1
    with pytest.raises(ValidationError):
        tool.invoke({"target_profile": profile, "max_results": 51})


# 验证模拟 CRM 对重复写入遵守幂等约定。
def test_fake_crm_contract_is_idempotent():
    crm = FakeCrmAdapter()
    payload = {"company_name": "Example Co"}

    first = crm.upsert(idempotency_key="provider-key", candidate=payload)
    replay = crm.upsert(idempotency_key="provider-key", candidate=payload)

    assert replay == first


# 验证环境变量能正确转换为运行配置。
def test_runtime_settings_read_environment(monkeypatch, tmp_path):
    # 此用例检查 SQLite 文件路径，避免开发机 .env.local 中的服务端参数影响测试。
    monkeypatch.setenv("LEAD_AGENT_DB_TYPE", "sqlite")
    monkeypatch.setenv("LEAD_AGENT_DATABASE_URL", "")
    monkeypatch.setenv("LEAD_AGENT_DB_PATH", str(tmp_path / "business.sqlite"))
    monkeypatch.setenv("LEAD_AGENT_CHECKPOINT_PATH", str(tmp_path / "graph.sqlite"))
    monkeypatch.setenv("LEAD_AGENT_HOST", "0.0.0.0")
    monkeypatch.setenv("LEAD_AGENT_PORT", "8123")
    monkeypatch.setenv("LEAD_AGENT_WORKER_POLL_SECONDS", "0.5")
    monkeypatch.setenv("LEAD_AGENT_LLM_EXTRACTION_ENABLED", "true")
    monkeypatch.setenv("LEAD_AGENT_TASK_MAX_EXECUTION_SECONDS", "120")

    settings = RuntimeSettings.from_env()

    assert settings.db_path == tmp_path / "business.sqlite"
    assert settings.checkpoint_path == tmp_path / "graph.sqlite"
    assert settings.host == "0.0.0.0"
    assert settings.port == 8123
    assert settings.worker_poll_seconds == 0.5
    assert settings.llm_extraction_enabled is True
    assert settings.task_max_execution_seconds == 120
