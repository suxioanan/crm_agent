"""第二轮审查，覆盖执行中断、坏数据隔离、并发止损和消息归属。"""

import json
from time import sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.cos_nodes import match, normalize, opportunity, review
from lead_agent.flow_extensions import loop
from lead_agent.flow_jobs import process_one


@pytest.fixture
def client(tmp_path):
    with TestClient(
        create_app(tmp_path / "tasks.sqlite", tmp_path / "check.sqlite"),
        headers={"X-Workbench": "local"},
    ) as c:
        yield c


def test_original_run_deduplication(client):
    body = {
        "profile": {"industry": ["物流"]},
        "request_id": str(uuid4()),
        "expected_version": 1,
    }
    a = client.post("/api/runs", json=body)
    assert a.status_code == 202
    b = client.post("/api/runs", json=body)
    assert b.json()["task_id"] == a.json()["task_id"]
    assert (
        client.post(
            "/api/runs", json={**body, "profile": {"industry": ["制造业"]}}
        ).status_code
        == 409
    )
    assert len(client.get("/api/runs").json()) == 1


def queue_approval(c):
    flow = dict(
        title="审批",
        nodes=[
            dict(
                kind="START",
                id="start",
                title="输入",
                x=0,
                y=0,
                config={"inputs": "message"},
            ),
            dict(
                kind="APPROVAL",
                id="check",
                title="审批",
                x=1,
                y=1,
                config={"question": "确认？"},
            ),
            dict(
                kind="END",
                id="end",
                title="输出",
                x=2,
                y=2,
                config={"result": "${check.approved}"},
            ),
            dict(
                kind="END", id="skip", title="退回", x=2, y=3, config={"result": "退回"}
            ),
        ],
        edges=[
            dict(source="start", target="check"),
            dict(source="check", target="end", port="yes"),
            dict(source="check", target="skip", port="no"),
        ],
    )
    key = c.post("/api/flows/new/publish", json={"flow": flow}).json()["id"]
    return c.post(
        "/api/flow-runs/" + key, json=dict(version=1, inputs={"message": "审批"})
    ).json()["id"]


def test_invalid_job_does_not_stop_worker(client):
    agent = client.app.state.agent
    jid = queue_approval(client)
    with agent.repository.connect() as db:
        db.execute("UPDATE studio_job SET payload=? WHERE id=?", ("{", jid))
    assert process_one(agent)
    with agent.repository.connect() as db:
        row = db.execute(
            "SELECT status,payload FROM studio_job WHERE id=?", (jid,)
        ).first()
        assert row["status"] == "FAILED" and row["payload"] == "{"
    assert client.get("/api/flow-jobs/" + jid).status_code == 409
    assert client.get("/api/evaluations").is_success
    next_id = queue_approval(client)
    assert process_one(agent)
    assert client.get("/api/flow-jobs/" + next_id).json()["status"] == "WAITING"


def test_stale_resume_rejected(client):
    agent = client.app.state.agent
    jid = queue_approval(client)
    assert process_one(agent)
    path = "/api/flow-jobs/" + jid
    assert client.post(
        path + "/approve", json={"node": "check", "approved": True}
    ).is_success
    with agent.repository.connect() as db:
        payload = json.loads(
            db.execute("SELECT payload FROM studio_job WHERE id=?", (jid,)).first()[
                "payload"
            ]
        )
        payload["resume"]["node"] = "other"
        db.execute(
            "UPDATE studio_job SET payload=? WHERE id=?", (json.dumps(payload), jid)
        )
    assert process_one(agent)
    row = client.get(path).json()
    assert row["status"] == "FAILED" and "result" not in row


def test_parallel_loop_stops_scheduling_on_error(monkeypatch):
    calls = []

    def run(ref, item, ctx, i):
        calls.append(i)
        if i == 0:
            raise ValueError("bad item")
        sleep(0.01)
        return item, {}

    monkeypatch.setattr("lead_agent.flow_extensions.invoke", run)
    with pytest.raises(ValueError):
        loop({"value": list(range(25)), "child": "wf", "workers": "2"}, {})
    assert len(calls) <= 2


SCOPE = dict(company="company", account="wx", peer="customer", sales="sales")


def sample(**extra):
    return dict(key="source", scope=SCOPE, quote="准备采购设备", **extra)


def test_quarantines_ambiguous_direction():
    page = {
        "items": [
            dict(
                source_id="yunke_warehouse",
                dataset="yunke_wechat_message",
                record_id="1",
                payload=dict(
                    company_code="company",
                    account_id="wx",
                    peer_id="customer",
                    sales_id="sales",
                    is_from_me=False,
                    peer_type="group",
                    room_id="grp",
                    text="准备采购设备",
                ),
            )
        ]
    }
    assert not normalize(dict(page=page, **SCOPE), {})["evidence"]


def test_unrelated_or_negative_facts_not_matched():
    data = opportunity({"evidence": [{**sample(), "quote": "不采购设备了"}]}, {})
    candidates = match(
        dict(
            facts=data["facts"], existing=[dict(id="x", scope=SCOPE, keywords=["设备"])]
        ),
        {},
    )
    assert candidates["count"] == 0


def test_review_does_not_accept_earlier_evidence():
    task = dict(
        scope=SCOPE,
        dimension="C1",
        source=[],
        baseline=["k1"],
        baseline_at="2026-11-22T10:00:00+08:00",
    )
    evidence = [{**sample(), "quote": "已确认验收时间", "at": "2026-11-22T01:59:59Z"}]
    decision = review(dict(tasks=[task], evidence=evidence), {})["reviews"][0]
    assert not decision["new_evidence"]


def test_invalid_admin_alias_config_does_not_break_other_pages(client, monkeypatch):
    monkeypatch.setenv("STUDIO_MODEL_CONNECTIONS", "[]")
    result = client.get("/api/studio-assets")
    assert result.is_success and result.json()["connections"] == ["default"]


def test_checkpoint_lost_never_restarts(client):
    agent = client.app.state.agent
    jid = queue_approval(client)
    assert process_one(agent)
    path = "/api/flow-jobs/" + jid
    assert client.post(
        path + "/approve", json={"node": "check", "approved": True}
    ).is_success
    agent._saver.delete_thread(jid)
    assert process_one(agent)
    row = client.get(path).json()
    assert row["status"] == "FAILED" and "检查点" in row["error"]
    assert len(row["trace"]) == 1


def test_resume_without_decision_cannot_restart(client):
    agent = client.app.state.agent
    jid = queue_approval(client)
    assert process_one(agent)
    with agent.repository.connect() as db:
        db.execute("UPDATE studio_job SET status='QUEUED' WHERE id=?", (jid,))
    assert process_one(agent)
    row = client.get("/api/flow-jobs/" + jid).json()
    assert row["status"] == "FAILED" and len(row["trace"]) == 1


def test_older_timestamp_from_real_plan():
    from lead_agent.cos_nodes import dimensions, gaps, plan

    dims = dimensions({"evidence": [sample(at="2026-11-22T10:00:00+08:00")]}, {})
    tasks = plan({**gaps(dims, {}), "owner": "test"}, {})["tasks"]
    task = next(t for t in tasks if t["dimension"] == "C1")
    new = {
        **sample(),
        "quote": "已确认验收时间",
        "key": "new",
        "at": "2026-11-22T02:00:01Z",
    }
    older = {**new, "key": "old", "at": "2026-11-22T01:59:59Z"}
    result = review(dict(tasks=[task], evidence=[new, older]), {})
    assert result["reviews"][0]["new_evidence"] == ["new"]


def test_boolean_decision_is_strict(client):
    jid = queue_approval(client)
    assert process_one(client.app.state.agent)
    path = "/api/flow-jobs/" + jid
    assert (
        client.post(
            path + "/approve", json={"node": "check", "approved": "yes"}
        ).status_code
        == 422
    )
    assert client.get(path).json()["status"] == "WAITING"
