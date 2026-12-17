from typing import TypedDict


class State(TypedDict, total=False):
    contact_candidates: list
    contact_review: dict
    opportunity: dict
    primary_contact: dict
    evidence: list
    history: list
    bindings: list
    load_archive: bool
    previous: dict
    baseline: str
    signature: str
    source_rows: list
    cycle_model: str
    cycle_code: str
    archive_gaps: list
    delta: dict
    evidence_mode: str
    archive: dict
    profiles: list
    memory: dict
    trust: dict
    proposals: list
    verification: dict
    role_decisions: list
    as_of: str | None
    audit: dict
    events: list
    verified: list
    issues: list
    scored: list
    control: dict
    context: dict
    versions: dict
    analysis_id: str
    raw: dict
    refs: dict
    analysis: dict
    total: int | None
    confirmed: bool
    gaps: list
    primary: str
    plan: dict
    task: dict
    feedback: dict
    task_review: dict
    gap_review: dict
    route: str
    completed: list
    result: dict
    # 只在单次授权快照入口使用。与本地业务表单隔离。
    tenant_id: str
    subject_id: str
    snapshot_id: str
    snapshot_version: int
    input: dict
    wait_for_evidence: bool
    confirmed_history: dict
    request: dict
    operation: str
    review: dict
    history_delta: dict
    review_batch: dict
    reports: dict
