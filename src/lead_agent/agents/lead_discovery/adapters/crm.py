from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256


# 远端可能已提交但本地没收到回执，重试时必须沿用原幂等键。
class CrmOutcomeUnknown(Exception):
    """The remote CRM may have committed the request before the connection failed."""


# CRM 写入回执，frozen 数据类可类比只读 Java record。
@dataclass(frozen=True)
class CrmRecord:
    # CRM 分配的记录 ID，供本地商机关联远端数据。
    record_id: str
    # 本次写入的企业名称。
    company_name: str


# 内存版 CRM，用于验证写入和重试行为，进程退出后记录消失。
class FakeCrmAdapter:
    """In-memory CRM test double with idempotent upsert behavior."""

    # 为当前模拟实例分别创建回执索引和请求计数器。
    def __init__(self) -> None:
        # 幂等键到首次写入回执的映射，类似 Map<String, CrmRecord>。
        self.records_by_key: dict[str, CrmRecord] = {}
        # 按幂等键统计所有调用次数，包括重复请求。
        self.calls_by_key: dict[str, int] = {}

    # 同一幂等键直接返回已有回执，首次调用才分配模拟 CRM 编号。
    def upsert(self, *, idempotency_key: str, candidate: dict) -> CrmRecord:
        self.calls_by_key[idempotency_key] = (
            self.calls_by_key.get(idempotency_key, 0) + 1
        )
        existing = self.records_by_key.get(idempotency_key)
        if existing:
            return existing
        record = CrmRecord(
            record_id="crm-" + sha256(idempotency_key.encode()).hexdigest()[:24],
            company_name=candidate["company_name"],
        )
        self.records_by_key[idempotency_key] = record
        return record
