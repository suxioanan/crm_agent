"""通用工作流回归测试，使用临时业务库与独立检查点。"""

import pytest
from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.flow_engine import Definition, catalog, validate
from lead_agent.flow_jobs import process_one


def node(kind, ident, **config):
    fields = catalog()[kind]["fields"]
    return dict(
        kind=kind,
        id=ident,
        title=kind,
        x=0,
        y=0,
        config={**{k: v[1] for k, v in fields.items()}, **config},
    )


def edge(a, b, port="next"):
    return dict(source=a, target=b, port=port)


def example():
    return dict(
        title="采购审批",
        nodes=[
            node("START", "start"),
            node("HTTP", "request", query="${start.message}"),
            node(
                "TOOL",
                "field",
                tool="json_field",
                text="${request.data}",
                key="message",
            ),
            node("CONDITION", "check", left="${field.value}"),
            node("AI", "extract", prompt="${field.value}", sample="采购20台"),
            node("APPROVAL", "review", question="确认${extract.answer}？"),
            node("END", "end", result="${extract.answer}"),
            node("END", "skip", result="退回"),
        ],
        edges=[
            edge("start", "request"),
            edge("request", "field"),
            edge("field", "check"),
            edge("check", "extract", "yes"),
            edge("check", "skip", "no"),
            edge("extract", "review"),
            edge("review", "end", "yes"),
            edge("review", "skip", "no"),
        ],
    )


def client(tmp_path):
    return TestClient(
        create_app(tmp_path / "studio.sqlite", tmp_path / "check.sqlite"),
        headers={"X-Workbench": "local"},
    )


@pytest.mark.parametrize("approve", [True, False])
def test_resume_snapshot(tmp_path, approve):
    f = example()
    with client(tmp_path) as c:
        book = c.post("/api/flows/new/publish", json={"flow": f}).json()
        key = book["id"]
        job = c.post(
            "/api/flow-runs/" + key, json={"version": 1, "inputs": {"message": "订单"}}
        ).json()
        assert process_one(c.app.state.agent)
        path = "/api/flow-jobs/" + job["id"]
        row = c.get(path).json()
        assert row["status"] == "WAITING"
        assert row["pending"]["question"] == "确认采购20台？"
        assert row["trace"][4]["params"]["prompt"] == "采购20台设备"
        f["nodes"][-2]["config"]["result"] = "新版本"
        payload = {"revision": book["draft"]["revision"], "flow": f}
        assert c.post("/api/flows/" + key + "/publish", json=payload).is_success
        assert c.post("/api/flows/" + key + "/draft", json=payload).status_code == 409
        assert (
            c.post(
                "/api/flow-runs/" + key,
                json={"version": 1, "inputs": {"message": "订单"}},
            ).status_code
            == 409
        )
    with client(tmp_path) as c:
        decision = {"node": "review", "approved": approve}
        assert c.post(path + "/approve", json=decision).status_code == 200
        assert c.post(path + "/approve", json=decision).status_code == 409
        assert process_one(c.app.state.agent)
        final = c.get(path).json()
        assert final["status"] == "COMPLETED"
        assert final["result"] == ("采购20台" if approve else "退回")
        assert len(final["trace"]) == 7
        assert not process_one(c.app.state.agent)


def test_branch_validation_and_reference():
    f = example()
    f["nodes"][-1]["config"]["result"] = "${extract.answer}"
    with pytest.raises(ValueError, match="无法引用"):
        validate(Definition.model_validate(f))
    f = example()
    f["edges"][-1]["target"] = "field"
    with pytest.raises(ValueError, match="循环"):
        validate(Definition.model_validate(f))


def test_offline_agent(tmp_path):
    with client(tmp_path) as c:
        f = dict(
            title="调用 Agent",
            nodes=[
                node("START", "start"),
                node(
                    "AGENT",
                    "lead",
                    agent_id="lead_discovery",
                    industry="${start.message}",
                ),
                node("END", "end", result="${lead.count}"),
            ],
            edges=[edge("start", "lead"), edge("lead", "end")],
        )
        key = c.post("/api/flows/new/draft", json={"flow": f}).json()["id"]
        job = c.post(
            "/api/flow-runs/" + key,
            json={"flow": f, "inputs": {"message": "制造业,物流"}},
        ).json()
        assert process_one(c.app.state.agent)
        assert c.get("/api/flow-jobs/" + job["id"]).json()["result"] == 2
        assert c.get("/api/runs").json() == []


def test_draft_and_offline_branch(tmp_path):
    with client(tmp_path) as c:
        f = example()
        f["nodes"][3]["config"]["right"] = "没有匹配的关键词"
        key = c.post("/api/flows/new/draft", json={"flow": f}).json()["id"]
        payload = {"flow": f, "inputs": {"message": "订单"}}
        assert (
            c.post(
                "/api/flow-runs/" + key, json={**payload, "external": True}
            ).status_code
            == 422
        )
        job = c.post("/api/flow-runs/" + key, json=payload).json()
        assert process_one(c.app.state.agent)
        data = c.get("/api/flow-jobs/" + job["id"]).json()
        assert data["result"] == "退回"
        assert len(data["trace"]) == 5
        f["edges"].pop()
        assert c.post("/api/flow-runs/" + key, json=payload).status_code == 422
        assert c.get("/api/flows/lead_discovery").status_code == 404


def test_agent_selection_required_and_pinned(tmp_path):
    from lead_agent.workflows import initial

    with client(tmp_path) as c:
        catalog_data = c.get("/api/flows").json()
        assert catalog_data["registry"]["AGENT"]["title"] == "Agent"
        assert catalog_data["agents"]["lead_discovery"]["outputs"] == [
            "companies",
            "count",
        ]
        f = dict(
            title="通用节点",
            nodes=[
                node("START", "start"),
                node("AGENT", "lead"),
                node("END", "end", result="${lead.count}"),
            ],
            edges=[edge("start", "lead"), edge("lead", "end")],
        )
        key = c.post("/api/flows/new/draft", json={"flow": f}).json()["id"]
        payload = dict(flow=f, inputs={"message": "测试"})
        for code in ["", "not_registered"]:
            f["nodes"][1]["config"]["agent_id"] = code
            assert c.post("/api/flow-runs/" + key, json=payload).status_code == 422
        f["nodes"][1]["config"] = {
            "agent_id": "lead_discovery",
            "industry": "制造业,物流",
        }
        first = c.post("/api/flow-runs/" + key, json=payload).json()
        base = initial().model_dump()
        base["max_results"] = 1
        assert c.post(
            "/api/workflow/publish", json={"flow": base, "revision": "builtin"}
        ).is_success
        second = c.post("/api/flow-runs/" + key, json=payload).json()
        for job, version, count in [(first, 1, 2), (second, 2, 1)]:
            assert process_one(c.app.state.agent)
            data = c.get("/api/flow-jobs/" + job["id"]).json()
            assert data["bindings"]["lead_discovery"]["version"] == version
            assert data["result"] == count


def test_http_and_model_contracts(tmp_path, monkeypatch):
    from contextlib import contextmanager

    import httpx

    class Provider:
        model_name = "fake"

        def generate_structured(self, *, system_prompt, user_prompt, response_model):
            assert user_prompt == "采购 25 台"
            return response_model(answer="25")

    @contextmanager
    def stream(method, url, **kwargs):
        assert method == "GET" and url == "https://fixture.invalid/data"
        assert kwargs["params"] == {"q": "订单"} and not kwargs["follow_redirects"]
        yield httpx.Response(
            200, json={"message": "采购 25 台"}, request=httpx.Request(method, url)
        )

    monkeypatch.setenv(
        "STUDIO_HTTP_ENDPOINTS", '{"demo":"https://fixture.invalid/data"}'
    )
    monkeypatch.setattr(httpx, "stream", stream)
    with TestClient(
        create_app(
            tmp_path / "data.sqlite", tmp_path / "cp.sqlite", model_provider=Provider()
        ),
        headers={"X-Workbench": "local"},
    ) as c:
        f = example()
        key = c.post("/api/flows/new/draft", json={"flow": f}).json()["id"]
        result = c.post(
            "/api/flow-runs/" + key,
            json={"flow": f, "inputs": {"message": "订单"}, "external": True},
        ).json()
        assert process_one(c.app.state.agent)
        row = c.get("/api/flow-jobs/" + result["id"]).json()
        assert row["pending"]["question"] == "确认25？"
