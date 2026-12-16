"""短事务、回执恢复、租约接管与云客语义边界。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pytest

from lead_agent.cos_nodes import combine, dimensions, gaps, opportunity, plan, review
from lead_agent.crm import FakeCrmAdapter
from lead_agent.repository import LeaseLost, task_lease


def prepare(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    agent.repository.submit_review(
        item_id=item["item_id"],
        tenant_id="tenant-a",
        reviewer_id="r",
        decision="approved",
        comment=None,
        expected_version=0,
        idempotency_key="test-approval",
        crm_action="create_or_update",
    )
    return agent.repository.pending_crm_commands(item["item_id"])[0]["idempotency_key"]


def test_receipt_survives_local_failure_and_restart(agent, profile):
    key = prepare(agent, profile)
    repo = agent.repository
    with patch.object(
        repo, "complete_crm_command", side_effect=OSError("injected write failure")
    ) as finish:
        assert agent.drain_crm_commands() == 1
        assert finish.call_count == 3
    assert agent.crm.calls_by_key[key] == 1
    staged = repo.get_crm_command(key)
    assert staged["status"] == "UNKNOWN" and staged["crm_record_id"]
    assert agent.drain_crm_commands() == 0
    assert not repo.claim_crm_command(key, "late-consumer", automatic=True)
    agent.crm = FakeCrmAdapter()
    assert agent.process_crm_commands() == 1
    final = repo.get_crm_command(key)
    assert (
        final["status"] == "SUCCEEDED"
        and final["crm_record_id"] == staged["crm_record_id"]
    )
    assert not agent.crm.calls_by_key


def test_multiple_crm_consumers(agent, profile):
    key = prepare(agent, profile)
    gate = Barrier(6)

    def consume(_):
        gate.wait(timeout=10)
        return agent.drain_crm_commands(worker_id="same-name")

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(consume, range(6))) == 1
    assert agent.crm.calls_by_key[key] == 1


def test_timeout_does_not_hot_loop(agent, profile):
    key = prepare(agent, profile)
    with patch.object(agent.crm, "upsert", side_effect=TimeoutError()) as remote:
        assert agent.drain_crm_commands() == 1
        assert agent.drain_crm_commands() == 0
        assert remote.call_count == 1
    assert agent.repository.get_crm_command(key)["status"] == "UNKNOWN"


def test_lost_worker_cannot_persist(agent, profile):
    task, _ = agent.enqueue_task("tenant-a", profile, "lease")
    repo = agent.repository
    tid = task["task_id"]
    repo.claim_next_task("first", lease_seconds=-1)
    assert repo.claim_next_task("second")["task_id"] == tid
    with task_lease(tid, "first"):
        with pytest.raises(LeaseLost):
            repo.persist_review_items(tid, "tenant-a", [])
        with pytest.raises(LeaseLost):
            repo.start_model_call(tid, 10)
        with pytest.raises(LeaseLost):
            repo.check_task_active(tid, "tenant-a")


def row(key, text, **kw):
    return dict(
        key=key,
        quote=text,
        scope={"company": "company", "account": "a", "peer": "p", "sales": "s"},
        **kw,
    )


def test_unknown_or_partial_time_not_proof():
    for rows in [
        [row("a", "采购")],
        [row("a", "采购", at="2026-01-01T00:00:00Z"), row("b", "预算")],
    ]:
        tasks = plan({**gaps(dimensions({"evidence": rows}, {}), {}), "owner": "s"}, {})
        result = review(
            {**tasks, "evidence": [row("c", "确认7月验收", at="2026-04-01T00:00:00Z")]},
            {},
        )
        assert not any(i["new_evidence"] for i in result["reviews"])
        assert any(i["time_unverified"] for i in result["reviews"])


def test_different_projects_never_combined():
    a = row("1", "准备采购温控设备", project_id="温控")
    b = row("2", "预算三万", project_id="供暖")
    with pytest.raises(ValueError):
        combine(dict(history=[a], current=[b]), {})
    assert not opportunity(dict(evidence=[a, b]), {})["detected"]


@pytest.mark.parametrize(
    "text",
    [
        "如果明年采购，再找你们",
        "我不是采购负责人",
        "客户说“准备采购十台”",
        "这只是采购制度",
        "需要你加我微信",
        "别人打算购买",
        "你们是采购部吗？",
    ],
)
def test_ambiguous_signal(text):
    assert not opportunity({"evidence": [row("1", text)]}, {})["detected"]


def test_customer_quote_is_a_signal():
    assert opportunity(
        {"evidence": [row("1", "请给这两套设备报价，周五前需要。")]}, {}
    )["detected"]


def test_cancel_after_durable_receipt(agent, profile):
    key = prepare(agent, profile)
    repo = agent.repository
    assert repo.claim_crm_command(key, "a")
    repo.stage_crm_receipt(key, "a", "record-1")
    repo.defer_crm_completion(key, "a")
    with repo.connect() as db:
        tid = db.execute(
            "SELECT task_id FROM review_items JOIN crm_commands USING(item_id) WHERE idempotency_key=?",
            (key,),
        ).first()["task_id"]
    assert repo.request_cancel(tid, "tenant-a")
    assert agent.process_crm_commands() == 1
    assert not agent.crm.calls_by_key
    assert repo.get_crm_command(key)["status"] == "SUCCEEDED"
    assert repo.get_crm_command(key)["crm_record_id"] == "record-1"


def test_upgrade_preserves_inline_history(tmp_path):
    import json

    from alembic import command

    from lead_agent.database import business_engine, migration_config, setup_lock
    from lead_agent.flow_jobs import job
    from lead_agent.repository import AgentRepository

    path = tmp_path / "old.sqlite"
    engine = business_engine(path)
    legacy = dict(
        inputs={},
        external=False,
        trace=[{"id": "old"}],
        evaluation={"passed": True},
        result="old result",
        assets={"kb": "private"},
        children={"child": {}},
        flow=dict(
            title="test",
            nodes=[
                dict(
                    kind="START",
                    id="start",
                    title="start",
                    x=0,
                    y=0,
                    config={"inputs": "message"},
                )
            ],
            edges=[],
        ),
    )
    with setup_lock(engine) as conn:
        cfg = migration_config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0005")
        conn.exec_driver_sql(
            "INSERT INTO studio_job(id,tenant_id,flow_id,version,title,status,created,updated,payload) VALUES ('j','t','wf',1,'title','COMPLETED','1','1',?)",
            (json.dumps(legacy),),
        )
    engine.dispose()
    repo = AgentRepository(path)
    with repo.connect() as db:
        assert (
            db.execute("SELECT version_num FROM alembic_version").first()["version_num"]
            == "0006"
        )
        info = json.loads(
            db.execute("SELECT detail FROM studio_evaluation WHERE job_id='j'").first()[
                "detail"
            ]
        )
        assert info["actual"] == "old result" and info["passed"]
        db.execute(
            "INSERT INTO studio_step(job_id,seq,detail) VALUES ('j',1,?)",
            (json.dumps({"id": "new"}),),
        )
        detail = job(db, "t", "j")
        assert detail["trace"] == [{"id": "old"}, {"id": "new"}]
        assert "assets" not in detail and "children" not in detail
        assert (
            json.loads(
                db.execute("SELECT payload FROM studio_job WHERE id='j'").first()[
                    "payload"
                ]
            )
            == legacy
        )
