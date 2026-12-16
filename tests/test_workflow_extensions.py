"""P1 / P2 组合测试，所有外部服务由本地替身接管。"""

import json

import pytest
from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.cos_nodes import dimensions, gaps, normalize, opportunity, plan, review
from lead_agent.flow_engine import catalog
from lead_agent.flow_jobs import process_one
from lead_agent.llm import ModelProviderError, ModelUsage, StructuredGeneration


def node(kind, ident, **config):
    return dict(
        kind=kind,
        id=ident,
        title=ident,
        x=1,
        y=1,
        config={**{k: v[1] for k, v in catalog()[kind]["fields"].items()}, **config},
    )


def flow(item, field):
    return dict(
        title="示例",
        nodes=[
            node("START", "start"),
            item,
            node("END", "end", result="${op." + field + "}"),
        ],
        edges=[dict(source="start", target="op"), dict(source="op", target="end")],
    )


def publish(c, f):
    res = c.post("/api/flows/new/publish", json=dict(flow=f))
    assert res.is_success, res.text
    return res.json()["id"]


def execute(c, key, value="crm", external=False, **kwargs):
    res = c.post(
        "/api/flow-runs/" + key,
        json=dict(version=1, inputs={"message": value}, external=external, **kwargs),
    )
    assert res.is_success, res.text
    while process_one(c.app.state.agent):
        pass
    return c.get("/api/flow-jobs/" + res.json()["id"]).json()


def asset(c, kind, **body):
    req = c.post("/api/studio-assets/new", json=dict(kind=kind, title=kind, body=body))
    assert req.is_success, req.text
    return req.json()["ref"]


@pytest.fixture
def client(tmp_path):
    with TestClient(
        create_app(tmp_path / "a.db", tmp_path / "b.db"),
        headers={"X-Workbench": "local"},
    ) as c:
        yield c


def integration(c):
    upper = publish(
        c, flow(node("TOOL", "op", tool="uppercase", text="${start.message}"), "value")
    )
    ref = upper + "@1"
    for kind, config, value, field, expected in [
        ("SUB_WORKFLOW", {}, "abc", "result", "ABC"),
        ("PARALLEL", {"second": ref}, "abc", "right", "ABC"),
        ("LOOP", {"workers": "2"}, '["z","a","x"]', "results", ["Z", "A", "X"]),
        ("LOOP", {"workers": "1"}, "[]", "results", []),
    ]:
        f = flow(node(kind, "op", child=ref, value="${start.message}", **config), field)
        result = execute(c, publish(c, f), value)
        assert result["status"] == "COMPLETED", result.get("error")
        assert result["result"] == expected
    f = flow(node("SUB_WORKFLOW", "op", child=ref, value="x"), "result")
    assert (
        c.post("/api/flows/" + upper + "/validate", json={"flow": f}).status_code == 422
    )
    kb = asset(c, "knowledge", text="温控试点验收记录。\n\n其他资料。")
    knowledge = publish(
        c, flow(node("KNOWLEDGE", "op", kb=kb, query="${start.message}"), "context")
    )
    assert execute(c, knowledge, "试点验收")["result"] == "温控试点验收记录。"
    suite = asset(
        c,
        "suite",
        cases=json.dumps(
            [
                dict(inputs={"message": "abc"}, expected="ABC", match="exact"),
                dict(inputs={"message": "a"}, expected="B"),
            ]
        ),
    )
    execute(c, upper, suite=suite)
    rows = c.get("/api/evaluations").json()
    assert sorted(r["passed"] for r in rows[:2]) == [False, True]


def test_composition(client):
    integration(client)


def metering(c):
    class Provider:
        model_name = "fixture"
        calls = 0

        def generate_structured_with_usage(self, **params):
            self.calls += 1
            if self.calls == 1:
                raise ModelProviderError("test")
            assert params["user_prompt"] == "客户 crm"
            return StructuredGeneration(
                params["response_model"](answer="采购"),
                ModelUsage(input_tokens=100, output_tokens=50),
            )

    c.app.state.agent.model_provider = Provider()
    model = asset(c, "model", connection="default", input_price="10", output_price="20")
    prompt = asset(c, "prompt", system="说明", user="客户 {{input}}")
    n = node("AI", "op", prompt="${start.message}")
    n.update(prompt_ref=prompt, model_ref=model, retries=1)
    key = publish(c, flow(n, "answer"))
    assert execute(c, key, external=True)["result"] == "采购"
    summary = c.get("/api/studio-assets").json()["summary"][0]
    assert summary["cost"] == pytest.approx(0.002)
    assert summary["failed"] == 1 and summary["unpriced"] == 1
    assert summary["tokens_in"] == 100
    n.update(
        retries=0, on_error="fallback", fallback='{"answer":"请核实","mode":"fallback"}'
    )
    c.app.state.agent.model_provider = Provider()
    assert (
        execute(c, publish(c, flow(n, "answer")), external=True)["result"] == "请核实"
    )


def test_model_retry(client):
    metering(client)


def test_scope_and_evidence():
    source = dict(
        company_code="co",
        sales_id="s",
        account_id="account",
        peer_id="p",
        direction="customer",
        media_kind="text",
        text="采购温控设备，计划试点",
    )

    def row(i, **fields):
        return dict(
            source_id="yunke_warehouse",
            dataset="yunke_wechat_message",
            record_id=str(i),
            payload={**source, **fields},
        )

    page = dict(
        items=[
            row(1),
            row(1),
            row(2, media_kind="voice"),
            row(3, sales_id="other"),
            row(4, media_kind="forward"),
            row(5, media_kind="voice", speaker_verified=True),
            row(6, direction="sales"),
        ],
        attachments_by_record={
            "yunke_warehouse/yunke_wechat_message/5": [
                dict(kind="wechat_voice", detail=dict(segments=[dict(text="预算待定")]))
            ]
        },
    )
    data = normalize(
        dict(page=page, company="co", sales="s", account="account", peer="p"), {}
    )
    assert data["coverage"]["usable"] == 2
    assert data["evidence"][1]["quote"] == "预算待定"
    assert opportunity(data, {})["detected"]
    tasks = plan(dict(**gaps(dimensions(data, {}), {}), owner="s"), {})
    assert tasks["count"] > 0
    assert all(
        x["status"] == "需要补证"
        for x in review(dict(**tasks, evidence=[]), {})["reviews"]
    )
    data["evidence"].append(dict(key="7", quote="取消采购"))
    assert not opportunity(data, {})["detected"]


def test_history_and_customer_scope():
    from lead_agent.cos_nodes import combine, match

    scope = dict(company="co", account="a", sales="s", peer="p")
    old = dict(key="old", quote="计划采购温控设备", scope=scope)
    new = dict(key="current", quote="预算三万", scope=scope)
    combined = combine(dict(history=[old], current=[old, new]), {})
    facts = opportunity(combined, {})
    assert combined["new_count"] == 1 and facts["detected"]
    assert not opportunity(combine(dict(history=[old], current=[old]), {}), {})[
        "detected"
    ]
    wrong = {**scope, "peer": "other"}
    with pytest.raises(ValueError):
        combine(dict(history=[old], current=[{**new, "scope": wrong}]), {})
    existing = [
        dict(id=1, keywords=["温控"], scope=scope),
        dict(id=2, keywords=["温控"], scope=wrong),
    ]
    result = match(dict(facts=facts["facts"], existing=existing), {})
    assert [r["id"] for r in result["candidates"]] == [1]


def test_version_isolation(client):
    ref = asset(client, "knowledge", text="试点旧版")
    key = publish(
        client, flow(node("KNOWLEDGE", "op", kb=ref, query="试点"), "context")
    )
    changed = dict(
        title="知识库", kind="knowledge", version=1, body={"text": "试点新版"}
    )
    path = "/api/studio-assets/" + ref.split("@")[0]
    assert client.post(path, json=changed).is_success
    assert client.post(path, json=changed).status_code == 409
    assert execute(client, key)["result"] == "试点旧版"
    assert client.post("/api/model-probe/" + ref, json={}).status_code == 404


def test_http_error_path(client, monkeypatch):
    import httpx

    monkeypatch.setenv("STUDIO_HTTP_ENDPOINTS", '{"demo":"https://invalid.example"}')
    calls = []

    def failing(*args, **kwargs):
        calls.append(True)
        raise httpx.ConnectTimeout("offline")

    monkeypatch.setattr(httpx, "stream", failing)
    n = node("HTTP", "op")
    n.update(retries=1, on_error="fallback", fallback='{"data":"无数据","status":503}')
    result = execute(client, publish(client, flow(n, "data")), external=True)
    assert len(calls) == 2 and result["result"] == "无数据"
    assert result["trace"][1]["output"]["_fallback"] == "ConnectTimeout"
