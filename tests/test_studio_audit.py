"""工作流审查：跨客户证据、异常输入、模型计量和长队列回归。"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.cos_nodes import (
    combine,
    dimensions,
    gaps,
    normalize,
    opportunity,
    plan,
    review,
)
from lead_agent.flow_engine import Answer
from lead_agent.llm import ModelOutputInvalid, OpenAICompatibleProvider
from lead_agent.studio_assets import generate

SCOPE = dict(company="co", sales="s", account="a", peer="alice")


def message(i, **values):
    return dict(
        source_id="yunke_warehouse",
        dataset="yunke_wechat_message",
        record_id=str(i),
        payload=dict(
            {
                "company_code": "co",
                "sales_id": "s",
                "account_id": "a",
                "peer_id": "alice",
                "direction": "customer",
                "text": "准备采购设备",
            },
            **values,
        ),
    )


def page(*rows, attachments=None):
    return normalize(
        {
            **SCOPE,
            "page": {"items": list(rows), "attachments_by_record": attachments or {}},
        },
        {},
    )


def evidence(key, quote, **values):
    return dict({"key": key, "scope": SCOPE, "quote": quote}, **values)


def test_bad_block_isolated():
    broken = message(1, message={"kind": "reply", "blocks": [{"kind": "text"}]})
    data = page(broken, message(2))
    assert len(data["issues"]) == 1 and len(data["evidence"]) == 1


def test_conflicts_reconcile():
    data = page(message(1), message(1, text="已取消采购"), message(2))
    assert len(data["issues"]) == data["coverage"]["excluded"] == 2


def test_attachment_type():
    data = page(
        message(1, media_kind="voice", speaker_verified=True),
        attachments={
            "yunke_warehouse/yunke_wechat_message/1": [
                {"kind": "ocr", "detail": {"body": {"text": "请采购"}}}
            ]
        },
    )
    assert not data["evidence"]


def test_cross_binding_history():
    with pytest.raises(ValueError):
        combine(
            dict(
                history=[evidence("a", "要购买", binding="old")],
                current=[evidence("b", "预算十万", binding="new")],
            ),
            {},
        )


def test_false_positive_negation():
    for quote in [
        "暂无采购计划",
        "暂时不打算购买",
        "采购已取消",
        "不用报价了",
        "暂不需要采购",
    ]:
        assert not opportunity(dict(evidence=[evidence("n", quote)]), {})["detected"], (
            quote
        )


def test_review_requires_same_customer_and_new_confirmation():
    rows = [evidence("e1", "准备采购设备", at="2026-11-19T08:00:00Z")]
    tasks = plan(
        dict(**gaps(dimensions(dict(evidence=rows), {}), {}), owner="销售"), {}
    )
    for row in [
        evidence(
            "e2",
            "确认7月20日验收",
            at="2026-11-20T08:00:00Z",
            scope={**SCOPE, "peer": "bob"},
        ),
        evidence("e3", "验收日期待定", at="2026-11-20T08:00:00Z"),
        evidence("e4", "验收时间？", at="2026-11-20T08:00:00Z"),
        evidence("e5", "确认7月20日验收", at="2026-11-20T08:00:00Z", new=False),
    ]:
        decisions = review(dict(**tasks, evidence=[row]), {})["reviews"]
        assert not any(r["new_evidence"] for r in decisions), row
    assert any(
        r["new_evidence"]
        for r in review(
            dict(
                **tasks,
                evidence=[evidence("e6", "确认7月20日验收", at="2026-11-20T08:00:00Z")],
            ),
            {},
        )["reviews"]
    )


@pytest.fixture
def client(tmp_path):
    with TestClient(
        create_app(tmp_path / "data.sqlite", tmp_path / "check.sqlite"),
        headers={"X-Workbench": "local"},
    ) as c:
        yield c


def test_waiting_approval_remains_visible(client):
    repo = client.app.state.agent.repository
    tenant = client.get("/api/graph").json()["tenant"]
    with repo.connect() as db:
        for i in range(102):
            db.execute(
                "INSERT INTO studio_job(id,tenant_id,flow_id,version,title,status,created,updated,payload) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    str(i),
                    tenant,
                    "wf_demo",
                    1,
                    "demo",
                    "COMPLETED" if i else "WAITING",
                    f"{i:04}",
                    "now",
                    "{}",
                ),
            )
    assert any(r["id"] == "0" for r in client.get("/api/flow-jobs").json())


def test_bad_model_response_is_billable(client):
    class Model:
        def with_structured_output(self, *args, **kwargs):
            return self

        def invoke(self, messages):
            return {
                "parsing_error": "bad",
                "raw": SimpleNamespace(
                    usage_metadata={"input_tokens": 100, "output_tokens": 50}
                ),
            }

    p = OpenAICompatibleProvider(
        provider_name="fake",
        api_key="",
        base_url="",
        model_name="fake",
        chat_model=Model(),
    )
    tenant = client.get("/api/graph").json()["tenant"]
    with pytest.raises(ModelOutputInvalid):
        generate(
            dict(
                provider=p,
                job="test",
                node="a",
                tenant=tenant,
                repo=client.app.state.agent.repository,
            ),
            "test",
            "test",
            Answer,
            dict(connection="default", input_price="10", output_price="20"),
        )
    row = client.get("/api/studio-assets").json()["usage"][0]
    assert row["status"] == "FAILED" and row["cost"] == pytest.approx(0.002)


def test_batch_retry_uses_same_records(client):
    import json
    from uuid import uuid4

    f = dict(
        title="回显",
        nodes=[
            dict(
                id="start",
                kind="START",
                title="开始",
                x=0,
                y=0,
                config={"inputs": "message"},
            ),
            dict(
                id="end",
                kind="END",
                title="结束",
                x=300,
                y=0,
                config={"result": "${start.message}"},
            ),
        ],
        edges=[dict(source="start", target="end")],
    )
    flow_id = client.post("/api/flows/new/publish", json={"flow": f}).json()["id"]
    suite = client.post(
        "/api/studio-assets/new",
        json=dict(
            title="样本",
            kind="suite",
            body=dict(
                cases=json.dumps(
                    [{"inputs": {"message": v}, "expected": v} for v in ("abc", "xyz")]
                )
            ),
        ),
    ).json()["ref"]
    path = "/api/flow-runs/" + flow_id
    body = dict(version=1, inputs={}, suite=suite, request_id=str(uuid4()))
    first = client.post(path, json=body)
    assert first.status_code == 202
    assert client.post(path, json=body).json()["id"] == first.json()["id"]
    assert client.post(path, json={**body, "external": True}).status_code == 409
    rows = [r for r in client.get("/api/evaluations").json() if r["suite"] == suite]
    assert len(rows) == 2 and all(r["total"] == 2 and not r["external"] for r in rows)


def test_no_model_sdk_retry(monkeypatch):
    kwargs = {}

    def configure(**config):
        kwargs.update(config)
        return object()

    monkeypatch.setattr("lead_agent.llm.ChatOpenAI", configure)
    OpenAICompatibleProvider(
        provider_name="test",
        api_key="fixture",
        base_url="https://fixture.invalid",
        model_name="test",
    )
    assert kwargs["max_retries"] == 0


def test_scope_and_version_integrity():
    data = page(message(1), message(2, direction="sales"), message(3, is_from_me=True))
    assert len(data["evidence"]) == 1 and data["coverage"]["excluded"] == 2
    assert not opportunity(
        dict(
            evidence=[
                evidence("1", "准备采购"),
                evidence("2", "已有预算", scope={**SCOPE, "sales": "other"}),
            ]
        ),
        {},
    )["detected"]


def test_denied_http_not_disguised_as_success(client, monkeypatch):
    import httpx

    from lead_agent.flow_jobs import process_one

    monkeypatch.setenv("STUDIO_HTTP_ENDPOINTS", '{"demo":"https://fixture.invalid"}')
    calls = []

    def denied(*args, **kwargs):
        calls.append(True)
        httpx.Response(
            403, request=httpx.Request("GET", "https://fixture.invalid")
        ).raise_for_status()

    monkeypatch.setattr(httpx, "stream", denied)
    f = dict(
        title="鉴权拒绝",
        nodes=[
            dict(
                id="start",
                kind="START",
                title="开始",
                x=0,
                y=0,
                config={"inputs": "message"},
            ),
            dict(
                id="http",
                kind="HTTP",
                title="请求",
                x=100,
                y=0,
                config={"endpoint": "demo", "sample": "{}", "query": "x"},
                retries=3,
                on_error="fallback",
                fallback='{"data":"ok","status":200}',
            ),
            dict(
                id="end",
                kind="END",
                title="结束",
                x=300,
                y=0,
                config={"result": "${http.data}"},
            ),
        ],
        edges=[dict(source="start", target="http"), dict(source="http", target="end")],
    )
    key = client.post("/api/flows/new/publish", json={"flow": f}).json()["id"]
    jid = client.post(
        "/api/flow-runs/" + key,
        json=dict(version=1, inputs={"message": "test"}, external=True),
    ).json()["id"]
    assert process_one(client.app.state.agent)
    result = client.get("/api/flow-jobs/" + jid).json()
    assert result["status"] == "FAILED" and len(calls) == 1 and "403" in result["error"]
