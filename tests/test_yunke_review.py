"""本地事件入口、主攻核实与定档边界。"""

import logging
from types import SimpleNamespace
from uuid import uuid4

import httpx
from test_role_profiles import BASE, client, reply, start
from test_workroom_cycles import case

from lead_agent.flow_jobs import process_one
from lead_agent.workroom_rules import observed_issue, operational_need
from lead_agent.yunke_review import Inbox

URL = "/api/pp-yunke/messages"
OK = {"action": "确认当前快照"}


def test_late_contact_and_manual(tmp_path):
    x = case()
    x["as_of"] = "2026-11-21T00:00:00+08:00"
    contact = x["primary_contact"]
    candidate = dict(
        **contact,
        opportunity_id=x["opportunity"]["id"],
        source="primary",
        registered_at="2026-11-22T00:00:00+08:00",
    )
    x["contact_candidates"] = [candidate]
    with client(tmp_path) as c:
        data = start(c, x)
        assert data["state"]["audit"]["holds"]
        r = reply(c, data, dict(action="核实主攻联系人"))
        assert r["pending"][0]["node"] == "verify_primary"
        proof = dict(
            contact=contact["id"],
            name=contact["name"],
            basis="当时已签字的项目对接名单",
        )
        reply(c, r, {**proof, "name": "错误姓名"}, 422)
        checked = reply(c, r, proof)
        assert not checked["state"]["audit"]["holds"]
        assert checked["state"]["contact_review"]["basis"] == proof["basis"]
        reply(c, checked, OK)
        candidate["registered_at"] = "2026-01-01T00:00:00+08:00"
        x["primary_contact"] = dict(name="未核实", verified=False)
        assert start(c, x)["state"]["context"]["primary_contact"]["id"] == contact["id"]
        x["contact_candidates"].append({**candidate, "id": str(uuid4())})
        assert start(c, x)["state"]["audit"]["holds"]


def test_unverified_contact_can_finish_as_draft(tmp_path):
    x = case()
    x["primary_contact"] = dict(name="未核实", verified=False)
    with client(tmp_path) as c:
        pending = reply(c, start(c, x), dict(action="核实主攻联系人"))
        assert pending["pending"][0]["schema"]["x-exit"] == "保留草稿"
        reply(c, pending, dict(action="保留草稿", basis="不可混入"), 422)
        reply(c, pending, {}, 422)
        done = reply(c, pending, dict(action="保留草稿"))
        assert done["status"] == "COMPLETED"
        assert done["result"]["result"]["status"] == "draft"
        assert not done["state"]["context"]["primary_contact"]["verified"]


def test_yunke_pending_and_corrections(tmp_path):
    x = case()
    op = x["opportunity"]["id"]
    a = dict(
        opportunity_id=op,
        source="wechat",
        locator="m1",
        quote="计划本周评审",
        occurred_at="2026-11-13T12:00:00+08:00",
    )

    def post(c, msg):
        return c.post(URL, json=dict(opportunity_id=op, messages=[msg]))

    def read(c, result):
        assert process_one(c.app.state.agent)
        return c.get(BASE + "/runs/" + result["id"]).json()

    with client(tmp_path) as c:
        assert post(c, a).status_code == 409
        reply(c, start(c, x), OK)
        assert post(c, {**a, "opportunity_id": str(uuid4())}).status_code == 422
        assert post(c, {**a, "role": "supporter"}).status_code == 422
        one = post(c, a).json()
        assert post(c, a).json()["duplicate"]
        old = read(c, one)
        assert old["trigger"] == "yunke"
        assert post(c, {**a, "quote": "已评审"}).status_code == 409
        two = post(c, {**a, "locator": "m2", "quote": "还需补充说明"}).json()
        assert two["pending"] == 2
        reply(c, old, OK, 409)
        current = read(c, two)
        assert len(current["state"]["delta"]["added"]) == 2
        reply(c, current, OK)
        assert post(c, a).json()["duplicate"]
        updated = read(c, post(c, {**a, "version": 2, "quote": "改到下周评审"}).json())
        assert len(updated["state"]["delta"]["changed"]) == 1
        assert post(c, a).status_code == 409
    with client(tmp_path, "other") as c:
        assert post(c, a).status_code == 409


def test_inbox_ack(tmp_path, monkeypatch):
    folder = tmp_path / "demo"
    folder.mkdir()
    path = folder / "event.yunke.json"
    path.write_bytes(b"{}")
    inbox = Inbox(
        SimpleNamespace(yunke_inbox=tmp_path, workbench_tenant="demo", port=8000)
    )
    calls = []

    def send(url, **kw):
        calls.append(kw)
        return httpx.Response(
            202 if len(calls) > 1 else 409,
            request=httpx.Request("POST", url),
            json={"id": "ag_demo"},
        )

    monkeypatch.setattr(httpx, "post", send)
    for _ in range(3):
        inbox.next_scan = 0
        inbox.poll(logging.getLogger("test"))
    assert len(calls) == 2 and path.with_suffix(".ack").exists()
    assert calls[0]["params"]["expected_tenant"] == "demo"


def test_score_guards():
    assert observed_issue("我们发现产量明显下降，出现停机")
    assert not observed_issue("如果我们发现产量明显下降，出现停机")
    assert not observed_issue("我看完成率偏低")
    assert operational_need("我建议增加下料次数")
    assert not operational_need("我不建议增加下料次数")
