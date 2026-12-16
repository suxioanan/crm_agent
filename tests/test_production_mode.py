"""在临时 SQLite 上验证两套启动入口、隔离和生产提案。"""

from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from test_cos_ppvvcc import Model

from lead_agent.api import create_app
from lead_agent.production import runs


def headers(settings):
    return {
        "Authorization": "Bearer " + settings.run_token,
        "X-Request-ID": str(uuid4()),
    }


def example(tenant="company-a"):
    op = str(uuid4())
    cid = str(uuid4())
    return dict(
        tenant_id=tenant,
        subject_id="seller-A",
        operation="ppvvcc",
        snapshot_id="s1",
        snapshot_version=3,
        as_of="2025-12-10T08:00:00+08:00",
        input=dict(
            opportunity=dict(
                id=op,
                name="仓库改造",
                customer_name="测试客户",
                stage_key="recommend_solution",
                stage_version=2,
                project_type="long",
            ),
            primary_contact=dict(id=cid, name="林主管", verified=True),
            evidence=[
                dict(
                    id=str(uuid4()),
                    opportunity_id=op,
                    version=1,
                    source="wechat",
                    medium="text",
                    speaker="林主管",
                    role="supporter",
                    author_contact_id=cid,
                    quote="采购及运营成本未确认，不能启动",
                    occurred_at="2025-12-09T08:00:00+08:00",
                )
            ],
        ),
    )


def test_modes(cfg, monkeypatch, tmp_path):
    assert not cfg.is_mock and not cfg.yunke_inbox
    with TestClient(create_app()) as api:
        assert api.get("/health").json()["is_mock"] is False
        assert set(inspect(api.app.state.store.engine).get_table_names()) == {
            "inference_run"
        }
        for path in [
            "/",
            "/api/debug-agents",
            "/api/pp-roles",
            "/api/pp-yunke/messages",
            "/internal/lead-agent/tasks",
            "/docs",
        ]:
            assert api.get(path).status_code == 404
        assert api.post("/runs", json={}).status_code == 401
        assert api.get("/runs/unknown").status_code == 401
    monkeypatch.setenv("IS_MOCK", "TRUE")
    with TestClient(create_app(cfg.db_path, tmp_path / "cp")) as debug:
        assert debug.get("/health").json()["is_mock"]
        assert debug.get("/api/debug-agents/ppvvcc").is_success
        assert not any(
            r.path == "/runs" for r in debug.app.routes if hasattr(r, "path")
        )
        assert debug.post("/runs", headers={"X-Workbench": "local"}).status_code in (
            404,
            405,
        )
    monkeypatch.setenv("IS_MOCK", "typo")
    with pytest.raises(ValueError, match="IS_MOCK"):
        create_app()


def test_signed_scope_and_dedup(cfg):
    body = example()
    with TestClient(create_app(), headers=headers(cfg)) as c:
        assert c.post("/runs", json=example("other")).status_code == 403
        for extra in [
            dict(load_archive=True),
            dict(evidence_mode="incremental"),
            dict(previous={}),
            dict(primary_contact={"name": "无依据"}),
        ]:
            bad = c.post("/runs", json={**body, "input": {**body["input"], **extra}})
            assert bad.status_code == 422 and "林主管" not in bad.text
        first = c.post("/runs", json=body)
        assert first.status_code == 202, first.text
        assert first.json() == c.post("/runs", json=body).json()
        assert c.post("/runs", json={**body, "snapshot_version": 4}).status_code == 409
        path = "/runs/" + first.json()["run_id"]
        assert c.get(path).json()["status"] == "QUEUED"
        store = c.app.state.store
        assert not store.process_one(replace(cfg, run_tenant="other"), Model())
        assert store.process_one(cfg, Model())
        assert not store.process_one(cfg, Model())
        receipt = c.get(path).json()
        assert receipt["status"] == "COMPLETED", receipt
        result = receipt["result"]
        assert (
            result["proposal_only"]
            and len(result["dimensions"]) == 6
            and len(result["gaps"]) == 2
        )
        assert not any(g.get("id") for g in result["gaps"])
        with store.engine.connect() as db:
            assert db.execute(select(runs.c.request)).scalar_one() is None


@pytest.mark.parametrize(
    "op,expected",
    [("task_review", "ready_for_confirmation"), ("gap_review", "needs_evidence")],
)
def test_review(cfg, op, expected):
    body = example()
    body.update(
        operation=op,
        review=dict(id="target", revision=2, target="成本确认", criteria="取得回复"),
    )
    with TestClient(create_app(), headers=headers(cfg)) as c:
        launch = c.post("/runs", json=body)
        launch.raise_for_status()
        store = c.app.state.store
        assert store.process_one(cfg, Model())
        got = c.get("/runs/" + launch.json()["run_id"]).json()
        assert got["status"] == "COMPLETED", got
        assert got["result"]["outcome"] == expected
        assert got["result"]["target_revision"] == 2
        assert "task" not in got["result"]


def test_timeout_and_failure(cfg):
    with TestClient(create_app(), headers=headers(cfg)) as c:
        run = c.post("/runs", json=example()).json()
        store = c.app.state.store
        assert store.claim(cfg.run_tenant, 0)
        assert not store.process_one(cfg, Model())
        assert store.read(cfg.run_tenant, run["run_id"])["error"] == "EXECUTION_TIMEOUT"
        run = c.post("/runs", headers=headers(cfg), json=example()).json()
        assert store.process_one(replace(cfg, model_max_calls_per_task=1), Model())
        assert store.read(cfg.run_tenant, run["run_id"])["error"] == "INFERENCE_FAILED"


def test_reject_untrusted_snapshot(cfg, monkeypatch):
    body = example()
    with TestClient(create_app(), headers=headers(cfg)) as c:
        body["input"]["evidence"][0]["opportunity_id"] = str(uuid4())
        assert c.post("/runs", json=body).status_code == 422
        body = example()
        body["input"]["evidence"][0].pop("author_contact_id")
        assert c.post("/runs", json=body).status_code == 422
        assert (
            c.post("/runs", json={**example(), "operation": "gap_review"}).status_code
            == 422
        )
        assert (
            c.post("/runs", json={**example(), "operation": "dispatch"}).status_code
            == 422
        )
        assert (
            c.post(
                "/runs", json={**example(), "as_of": "2025-01-01T08:00:00+08:00"}
            ).status_code
            == 422
        )
        assert not c.app.state.store.process_one(cfg, Model())
    monkeypatch.setenv("LEAD_AGENT_RUN_TOKEN", "")
    with pytest.raises(ValueError, match="LEAD_AGENT_RUN_TOKEN"):
        create_app()
