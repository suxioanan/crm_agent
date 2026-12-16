"""P1 商机档案、身份绑定、分档规则回归，使用本地合成数据。"""

import json
from copy import deepcopy
from uuid import uuid4

import pytest

from lead_agent import workroom_memory as memory
from lead_agent import workroom_rules as rules
from lead_agent.agents.ppvvcc import WorkroomAgent
from lead_agent.cos_workroom import Binding, Case, snapshot


@pytest.fixture
def case():
    data = deepcopy(WorkroomAgent.examples[1])
    data["opportunity"]["id"] = str(uuid4())
    data["primary_contact"]["id"] = str(uuid4())
    data["evidence"][0].update(identity_key="scoped:1", role="unknown", locator="m1")
    data.update(load_archive=True, as_of="2026-11-15T13:00:00+08:00")
    return Case.model_validate(data).model_dump(mode="json")


def bind(case, **kw):
    row = dict(
        contact_id=case["primary_contact"]["id"],
        identity_key="scoped:1",
        method="confirmed",
        role="power_supporter",
        role_basis="经客户核实",
        valid_from="2026-11-01T00:00:00Z",
    )
    return Binding.model_validate({**row, **kw}).model_dump(mode="json")


def build(case, links, archive=None):
    state = {**case, "bindings": links, **snapshot(case), "archive": archive or {}}
    state.update(memory.merge(state))
    state.update(memory.resolve(state))
    state.update(rules.coverage(state))
    return state


def test_role_and_identity(case):
    linked = build(case, [bind(case)])
    row = linked["context"]["evidence"][0]
    assert row["author_contact_id"] == case["primary_contact"]["id"]
    event = dict(kind="approval", dimension="P2", quote="已批准采购合同签署")
    assert rules.grade(event, row) == 5
    for mode in ["candidate", "exact"]:
        s = build(case, [bind(case, method=mode, role="unknown", role_basis="")])
        assert s["memory"]["identity"][mode] == 1
        r = s["context"]["evidence"][0]
        assert ("author_contact_id" in r) == (mode == "exact")
        assert rules.grade(event, r) is None
    with pytest.raises(ValueError):
        bind(case, method="candidate")
    with pytest.raises(ValueError):
        bind(case, role_basis="")
    for limits in [
        dict(valid_from="2026-11-13T00:00:00Z"),
        dict(valid_to=case["evidence"][0]["occurred_at"]),
    ]:
        assert build(case, [bind(case, **limits)])["memory"]["identity"] == {
            "outside": 1
        }
    both = build(case, [bind(case), bind(case, contact_id=str(uuid4()))])
    assert both["audit"]["holds"]
    assert both["context"]["evidence"][0]["role"] == "unknown"
    case["evidence"][0]["role"] = "sales"
    assert build(case, [bind(case)])["memory"]["identity"] == {"sales": 1}


@pytest.mark.parametrize("medium", ["voice", "image", "call", "reply"])
def test_non_written(case, medium):
    case["evidence"][0].update(medium=medium, written=True)
    r = build(case, [bind(case)])["context"]["evidence"][0]
    assert not r["written"]
    if medium in ("image", "call"):
        assert r["role"] == "unknown"


def test_archive_scope_and_cutoff(case, tmp_path, monkeypatch):
    monkeypatch.setenv("PPVVCC_HISTORY_DIR", str(tmp_path))
    oid = case["opportunity"]["id"]
    f = tmp_path / "demo" / (oid + ".json")
    f.parent.mkdir()
    current = dict(case["evidence"][0], opportunity_id=oid)
    past = {**current, "occurred_at": "2026-11-02T00:00:00Z", "locator": "m0"}
    after = {**current, "occurred_at": "2026-11-15T06:00:00Z", "locator": "m2"}
    doc = dict(
        opportunity_id=oid,
        customer_name=case["opportunity"]["customer_name"],
        records=[current, past, after],
        bindings=[bind(case)],
    )
    f.write_text(json.dumps(doc))
    archive = memory.prepare("demo", case)["archive"]
    state = build(case, [], archive)
    assert state["memory"]["added"] == 1
    assert state["memory"]["after_cutoff"] == state["memory"]["duplicates"] == 1
    assert state["memory"]["identity"] == {"confirmed": 2}
    assert len(state["versions"]) == 2
    with pytest.raises(ValueError):
        memory.prepare("../", case)
    with pytest.raises(OSError):
        memory.prepare("other", case)
    doc["records"][0]["version"] = 2
    f.write_text(json.dumps(doc))
    assert build(case, [], memory.prepare("demo", case)["archive"])["audit"]["holds"]
    doc["records"][0]["opportunity_id"] = str(uuid4())
    f.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        memory.prepare("demo", case)


def test_potential_only(case):
    case["evidence"][0].update(quote="请把这份预算向董事长汇报", role="sales")
    s = build(case, [])
    s["events"] = []
    s.update(rules.timeline(s))
    assert next(d["score"] for d in rules.score(s)["scored"] if d["key"] == "P2") == 1
    for text in (
        "我会把方案给我们老板汇报",
        "报价不需要给老板汇报",
        "老板你好",
        "请转发报价",
    ):
        assert not rules.potential_decider(text)


def test_batching(case):
    state = build(case, [])
    sample = state["context"]["evidence"][0]
    state["context"]["evidence"] = [{**sample, "id": str(uuid4())} for _ in range(74)]
    requests = []

    class Mock:
        def generate_structured(self, **kw):
            req = json.loads(kw["user_prompt"])["input"]["evidence"]
            requests.append([item["id"] for item in req])
            return rules.Findings(events=[])

    result = rules.extract(Mock(), state)
    assert len(requests) == 2
    assert set(requests[0] + requests[1]) == set(result["refs"])
    assert len(set(requests[0]) & set(requests[1])) == 2


def test_retry_only_failed_range(case):
    from lead_agent.llm import ModelOutputInvalid

    s = build(case, [])
    s["context"]["evidence"] *= 4
    seen = []

    class Model:
        def generate_structured(self, **kw):
            rows = json.loads(kw["user_prompt"])["input"]["evidence"]
            seen.append([r["id"] for r in rows])
            if len(rows) > 2:
                raise ModelOutputInvalid("bad format")
            return rules.Findings(events=[])

    rules.extract(Model(), s)
    assert seen[0] == seen[1] + seen[2]


def test_quantity_change_not_another_project(case):
    row = case["evidence"][0]
    row.update(quote="最后计划少做三套，数量调整", role="unknown")
    s = build(case, [])
    s["events"] = [
        dict(
            ref="E1",
            kind="mismatch",
            topic="数量变更",
            quote=row["quote"],
            prior="",
            dimension="C1",
        )
    ]
    s.update(rules.timeline(s))
    assert s["audit"]["risks"] and not s["audit"]["holds"]


def test_quantity_repeat(case):
    current = case["evidence"][0]
    current.update(quote="算错了，多算两件", role="unknown")
    copy_row = {
        **current,
        "occurred_at": "2026-10-31T12:00:00Z",
        "medium": "voice",
        "locator": "m2",
    }
    earlier = {
        **current,
        "occurred_at": "2026-10-30T12:00:00Z",
        "quote": "要250件",
        "locator": "m3",
    }
    case.update(history=[copy_row, earlier])
    s = build(case, [])
    s["events"] = []
    s.update(rules.timeline(s))
    assert len(s["issues"]) == 1
    assert len(s["audit"]["conflicts"]) == 2
