from typing import TypedDict


class State(TypedDict, total=False):
    case: dict
    prompt: dict
    draft: list
    usage: dict
    dimensions: dict
    gaps: list
    primary: str
    plan: dict
    decision: dict
    task: dict
    reply: dict
    semantic_review: bool
    check: dict
    acceptance: dict
    closed: dict
    result: dict
