from __future__ import annotations

from typing import Literal, TypedDict
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator


def normalize_url(value: str) -> str:
    parsed = urlsplit(str(value).strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("source URL must be an absolute HTTP URL")
    host = parsed.hostname.lower()
    if parsed.username or parsed.password:
        raise ValueError("source URL must not contain credentials")
    port = parsed.port
    if port and (parsed.scheme.lower(), port) not in {("http", 80), ("https", 443)}:
        host = f"{host}:{port}"
    return urlunsplit((parsed.scheme.lower(), host, parsed.path or "/", parsed.query, ""))


def normalize_domain(value: str) -> str:
    domain = str(value).strip().lower().rstrip(".").removeprefix("www.")
    if not domain or "/" in domain or ":" in domain or " " in domain:
        raise ValueError("domain must be a hostname")
    return domain


class TargetProfile(BaseModel):
    industry: list[str] = Field(min_length=1)
    regions: list[str] = Field(default_factory=list)
    excluded_industries: list[str] = Field(default_factory=list)
    required_fields: list[str] = Field(
        default_factory=lambda: ["company_name", "source_url"]
    )
    target_company_domain: str | None = None
    target_company_name: str | None = None
    requested_fields: list[str] = Field(default_factory=list)


class Evidence(BaseModel):
    source_url: HttpUrl
    title: str
    summary: str
    observed_at: str

    @field_validator("source_url", mode="before")
    @classmethod
    def canonical_url(cls, value: str) -> str:
        return normalize_url(value)


class LeadCandidate(BaseModel):
    company_name: str = Field(min_length=1)
    normalized_name: str = Field(min_length=1)
    website: HttpUrl
    domain: str = Field(min_length=1)
    industry: list[str] = Field(default_factory=list)
    location: str | None = None
    business_signals: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)

    @field_validator("website", mode="before")
    @classmethod
    def canonical_website(cls, value: str) -> str:
        return normalize_url(value)

    @field_validator("domain", mode="before")
    @classmethod
    def canonical_domain(cls, value: str) -> str:
        return normalize_domain(value)

    @model_validator(mode="after")
    def require_signal_evidence(self) -> "LeadCandidate":
        if self.website.host.removeprefix("www.") != self.domain:
            raise ValueError("candidate domain must match website host")
        if self.business_signals and not self.evidence:
            raise ValueError("business signals must include source evidence")
        return self

    @property
    def dedup_key(self) -> str:
        return self.domain


class ExtractedCandidateFacts(BaseModel):
    company_name: str = Field(min_length=1)
    normalized_name: str = Field(min_length=1)
    industry: list[str] = Field(default_factory=list)
    location: str | None = None
    business_signals: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)


class MatchResult(BaseModel):
    matched: bool
    reasons: list[str]
    missing_fields: list[str] = Field(default_factory=list)


class ScoreResult(BaseModel):
    score: int = Field(ge=0, le=100)
    grade: Literal["A", "B", "C", "D"]
    reasons: list[str]
    risk_flags: list[str] = Field(default_factory=list)


class TaskStatus:
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_REVIEW = "WAITING_REVIEW"
    COMPLETED = "COMPLETED"
    PARTIAL_COMPLETED = "PARTIAL_COMPLETED"
    FAILED = "FAILED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"


class ReviewDecision:
    APPROVED = "approved"
    REJECTED = "rejected"
    NEED_MORE_DATA = "need_more_data"
    MERGE_DUPLICATE = "merge_duplicate"


class LeadAgentState(TypedDict, total=False):
    task_id: str
    tenant_id: str
    target_profile: dict
    candidates: list[dict]
    matched_candidates: list[dict]
    scored_candidates: list[dict]
    review_item_ids: list[str]
    review_complete: bool
    status: str
    schema_version: int
    errors: list[str]
