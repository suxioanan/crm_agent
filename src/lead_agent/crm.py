from __future__ import annotations

from dataclasses import dataclass


class CrmOutcomeUnknown(Exception):
    """The remote CRM may have committed the request before the connection failed."""


@dataclass(frozen=True)
class CrmRecord:
    record_id: str
    company_name: str


class FakeCrmAdapter:
    """In-memory CRM test double with idempotent upsert behavior."""

    def __init__(self) -> None:
        self.records_by_key: dict[str, CrmRecord] = {}
        self.calls_by_key: dict[str, int] = {}

    def upsert(self, *, idempotency_key: str, candidate: dict) -> CrmRecord:
        self.calls_by_key[idempotency_key] = self.calls_by_key.get(idempotency_key, 0) + 1
        existing = self.records_by_key.get(idempotency_key)
        if existing:
            return existing
        record = CrmRecord(
            record_id=f"crm-{len(self.records_by_key) + 1}",
            company_name=candidate["company_name"],
        )
        self.records_by_key[idempotency_key] = record
        return record
