"""用独立 SQLite 验证从画布定义到 Worker 执行的版本隔离。"""

from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.workflows import initial, snapshot

PROFILE = {"industry": ["制造业", "物流"]}


def branch():
    flow = initial().model_dump()
    flow["nodes"] += [
        dict(kind="condition", id="condition_a", x=0, y=200, value=2),
        dict(kind="filter", id="filter_a", x=0, y=390, value=96),
    ]
    flow["edges"] = [e for e in flow["edges"] if e["source"] != "score"] + [
        dict(source="score", target="condition_a"),
        dict(source="condition_a", port="yes", target="filter_a"),
        dict(source="condition_a", port="no", target="persist_review_items"),
        dict(source="filter_a", target="persist_review_items"),
    ]
    return flow


def client_for(tmp_path):
    return TestClient(
        create_app(tmp_path / "db.sqlite", tmp_path / "cp.sqlite"),
        headers={"X-Workbench": "local"},
    )


def test_versions_and_resume(tmp_path):
    with client_for(tmp_path) as c:
        agent = c.app.state.agent
        tenant = c.get("/api/graph").json()["tenant"]

        def enqueue(key, owner=tenant):
            return agent.enqueue_task(owner, PROFILE, key)[0]["task_id"]

        def read(key):
            return c.get("/api/runs/" + key).json()

        first = enqueue("before")
        flow = branch()
        data = {"revision": "builtin", "flow": flow}
        draft = c.post("/api/workflow/draft", json=data).json()
        assert c.post("/api/workflow/publish", json=data).status_code == 409
        data["revision"] = draft["revision"]
        v2 = c.post("/api/workflow/publish", json=data).json()
        assert v2["history"][0]["version"] == 2
        assert (
            c.post(
                "/api/runs", json={"profile": PROFILE, "expected_version": 1}
            ).status_code
            == 409
        )
        second = enqueue("after")
        other = enqueue("other", "other-tenant")
        assert snapshot(agent.repository, other)[0] == 1
        assert c.get("/api/runs/" + other).status_code == 404
        debug = c.post(
            "/api/runs", json={"profile": PROFILE, "expected_version": 2}
        ).json()["task_id"]
        flow["nodes"][-1]["value"] = 100
        data["revision"] = v2["revision"]
        assert c.post("/api/workflow/publish", json=data).status_code == 200
        third = enqueue("third")
        agent.drain_task_queue()
        rows = [read(k) for k in [first, second, third, debug]]
        assert [r["task"]["workflow_version"] for r in rows] == [1, 2, 3, 2]
        assert [len(r["items"]) for r in rows] == [2, 1, 0, 1]
        assert rows[2]["task"]["status"] == "COMPLETED"
        item = rows[-1]["items"][0]
        assert c.post(
            f"/api/runs/{debug}/review/" + item["item_id"],
            json={"version": 0, "decision": "approved"},
        ).is_success
        agent.drain_task_queue()
        agent.drain_crm_commands()
        assert read(debug)["task"]["status"] == "COMPLETED"
        assert read(debug)["task"]["workflow_version"] == 2


def test_preview_branch_and_validation(tmp_path):
    with client_for(tmp_path) as c:
        flow = branch()
        flow["nodes"][-2]["value"] = 3
        flow["system"] = "Custom prompt"
        task = c.post(
            "/api/runs",
            json={"profile": PROFILE, "preview": flow, "expected_version": 0},
        ).json()["task_id"]
        c.app.state.agent.drain_task_queue()
        row = c.get("/api/runs/" + task).json()
        assert len(row["items"]) == 2
        assert not any(e.get("node") == "filter_a" for e in row["events"])
        assert any(
            "Custom prompt" in call["system"]
            for e in row["events"]
            for call in e.get("calls", [])
        )
        data = {"flow": flow, "revision": "builtin"}
        flow["edges"][-1]["target"] = "condition_a"
        assert c.post("/api/workflow/validate", json=data).status_code == 422
        flow["edges"].pop()
        assert c.post("/api/workflow/publish", json=data).status_code == 422
        assert c.post("/api/workflow/draft", json=data).status_code == 200
        assert (
            c.post("/api/runs", json={"profile": PROFILE, "preview": flow}).status_code
            == 422
        )
        flow["nodes"][-1]["kind"] = "python"
        assert c.post("/api/workflow/draft", json=data).status_code == 422
