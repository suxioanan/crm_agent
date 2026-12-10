from __future__ import annotations

from typing import Protocol

from lead_agent.crm import CrmRecord
from lead_agent.models import TargetProfile


class CandidateSource(Protocol):
    def search(self, target_profile: TargetProfile, max_results: int) -> list[dict]:
        """Return raw candidate payloads with source evidence attached."""

    def enrich(
        self,
        target_profile: TargetProfile,
        company_domain: str,
        requested_fields: list[str],
    ) -> list[dict]:
        """Return targeted updates for one company without starting a broad search."""


class CrmAdapter(Protocol):
    def upsert(self, *, idempotency_key: str, candidate: dict) -> CrmRecord:
        """Idempotently create or update a CRM record."""


FIXTURE_CANDIDATES = [
    {
        "company_name": "示例智造科技有限公司",
        "normalized_name": "示例智造科技",
        "website": "https://smart-factory.example",
        "domain": "smart-factory.example",
        "industry": ["制造业", "工业软件"],
        "location": "上海",
        "business_signals": ["近期招聘供应链系统产品负责人"],
        "evidence": [
            {
                "source_url": "https://smart-factory.example/jobs/1",
                "title": "供应链系统产品负责人招聘",
                "summary": "招聘信息提及供应链系统建设和数字化升级项目。",
                "observed_at": "2026-12-03T00:00:00Z",
            }
        ],
        "confidence": 0.86,
    },
    {
        "company_name": "示例物流网络有限公司",
        "normalized_name": "示例物流网络",
        "website": "https://logistics-network.example",
        "domain": "logistics-network.example",
        "industry": ["物流", "供应链"],
        "location": "江苏",
        "business_signals": ["新增区域仓配中心"],
        "evidence": [
            {
                "source_url": "https://logistics-network.example/news/expansion",
                "title": "区域仓配网络扩建",
                "summary": "公司公告在江苏新增仓配中心并升级运营系统。",
                "observed_at": "2026-12-02T00:00:00Z",
            }
        ],
        "confidence": 0.78,
    },
]


class FixtureCandidateSource:
    def __init__(self, candidates: list[dict] | None = None) -> None:
        self.candidates = candidates if candidates is not None else FIXTURE_CANDIDATES

    def search(self, target_profile: TargetProfile, max_results: int) -> list[dict]:
        del target_profile
        return [dict(candidate) for candidate in self.candidates[:max_results]]

    def enrich(
        self,
        target_profile: TargetProfile,
        company_domain: str,
        requested_fields: list[str],
    ) -> list[dict]:
        del target_profile, requested_fields
        domain = company_domain.lower().removeprefix("www.")
        return [
            dict(candidate)
            for candidate in self.candidates
            if candidate["domain"].lower().removeprefix("www.") == domain
        ][:1]
