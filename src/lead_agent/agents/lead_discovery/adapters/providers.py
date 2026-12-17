from __future__ import annotations

from typing import Protocol

from lead_agent.agents.lead_discovery.adapters.crm import CrmRecord
from lead_agent.agents.lead_discovery.schemas import TargetProfile


# 企业数据源接口，工作流只依赖搜索和定向补查两种能力。
class CandidateSource(Protocol):
    # 按画像和数量上限返回带来源的企业原始资料。
    def search(self, target_profile: TargetProfile, max_results: int) -> list[dict]:
        """Return raw candidate payloads with source evidence attached."""

    # 限定一家企业及待补字段，避免补资料时重新搜索整个市场。
    def enrich(
        self,
        target_profile: TargetProfile,
        company_domain: str,
        requested_fields: list[str],
    ) -> list[dict]:
        """Return targeted updates for one company without starting a broad search."""


# CRM 写入接口，允许服务层注入真实客户端或内存替身。
class CrmAdapter(Protocol):
    # 依据幂等键创建或更新记录，返回可关联的 CRM 回执。
    def upsert(self, *, idempotency_key: str, candidate: dict) -> CrmRecord:
        """Idempotently create or update a CRM record."""


# 内置的示例企业与证据，支持离线演示和自动化测试。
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


# 使用内置样本的实现，便于在外部数据接口尚未接通时运行工作流。
class FixtureCandidateSource:
    # 允许测试传入自定义样本，传空列表可模拟搜不到企业。
    def __init__(self, candidates: list[dict] | None = None) -> None:
        # 当前数据源持有的候选列表，仅在未传入时采用默认样本。
        self.candidates = candidates if candidates is not None else FIXTURE_CANDIDATES

    # 从样本头部截取指定数量并浅拷贝各记录，画像筛选留给后续节点。
    def search(self, target_profile: TargetProfile, max_results: int) -> list[dict]:
        del target_profile
        return [dict(candidate) for candidate in self.candidates[:max_results]]

    # 忽略大小写及 www. 前缀按域名查找，最多返回一条完整样本，未按字段裁剪。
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
