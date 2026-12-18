"""使用本地临时库，不依赖真实模型，也不访问 COS。"""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from lead_agent.agent_registry import discover
from lead_agent.agents.customer_demand import examples, graph, schemas
from lead_agent.agents.customer_demand.adapters.production import ProductionAdapter
from lead_agent.api import create_app
from lead_agent.flow_jobs import process_one


class FakeModel:
    model_name = "local-test"

    def __init__(self, demand=True, ref="E5"):
        self.demand = demand
        self.ref = ref
        self.calls = 0

    def generate_structured(self, *, system_prompt, user_prompt, response_model):
        self.calls += 1
        if response_model is schemas.DemandAnalysis:
            return response_model(
                pain=None, product="智能温控设备" if self.demand else None,
                quantity=None, budget=None, delivery_date=None,
                intention="高" if self.demand else "未知", has_demand=self.demand,
                evidence_ids=[self.ref] if self.demand else [],
            )
        assert response_model is schemas.FollowUpAdvice
        return response_model(advice="请核实采购数量")


@pytest.mark.parametrize("decision,expected", [
    ("确认", "CONFIRMED"), ("驳回", "REJECTED"), (None, "NO_DEMAND"),
])
def test_run(tmp_path, monkeypatch, decision, expected):
    monkeypatch.setenv("IS_MOCK", "true")
    model = FakeModel(demand=decision is not None)
    app = create_app(tmp_path / "d.db", tmp_path / "cp.db", model_provider=model)
    with TestClient(app, headers={"X-Workbench": "local"}) as c:
        url = "/api/debug-agents/customer_demand"
        spec = c.get(url).raise_for_status().json()
        assert spec["nodes"] == 11
        body = dict(inputs=spec["graph"]["sample"], revision=spec["revision"],
                    request_id=str(uuid4()))
        job = c.post(url + "/runs", json=body).raise_for_status().json()
        path = url + "/runs/" + job["id"]
        assert process_one(app.state.agent)
        row = c.get(path).raise_for_status().json()
        if decision:
            assert row["status"] == "WAITING"
            pending = row["pending"][0]
            assert pending["node"] == "human_review"
            reply = {"decision": decision, "comment": "演示复核"}
            resume = {"token": row["token"], "answers": {pending["id"]: reply}}
            c.post(path + "/resume", json=resume).raise_for_status()
            assert process_one(app.state.agent)
            row = c.get(path).raise_for_status().json()
        assert row["status"] == "COMPLETED"
        assert row["result"]["status"] == expected
        assert model.calls == (2 if decision else 1)


@pytest.mark.parametrize("ref", ["E2", "E4", "E99"])
def test_bad_ref(ref):
    # E2 是销售，E4 是图片，E99 不存在。
    runner = discover()["customer_demand"].compile(model=FakeModel(ref=ref))
    with pytest.raises(ValueError, match="引用"):
        runner.invoke(examples.sample())


def test_duplicate_id():
    data = examples.sample()
    data["messages"][1]["id"] = "E1"
    with pytest.raises(ValueError, match="编号不能重复"):
        schemas.DemandInput.model_validate(data)


def test_proposal_only():
    runner = graph.build_graph(FakeModel(), ProductionAdapter()).compile()
    out = runner.invoke(examples.sample())
    assert out["status"] == "PENDING_CONFIRM"
    assert "decision" not in out
