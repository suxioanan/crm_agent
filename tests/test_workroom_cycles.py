"""跨周期跟踪。通过独立调试任务验证真实中断、恢复和业务库版本。"""

from copy import deepcopy
from uuid import uuid4

from fastapi.testclient import TestClient
from test_cos_ppvvcc import Model
from test_role_profiles import client, reply, start

from lead_agent.agents.ppvvcc import WorkroomAgent
from lead_agent.api import create_app


def case():
    x = deepcopy(WorkroomAgent.examples[0])
    x["opportunity"]["id"] = str(uuid4())
    x["primary_contact"]["id"] = str(uuid4())
    x["evidence"] = [
        {
            **x["evidence"][-1],
            "quote": "采购及运营成本未确认，不能启动",
            "id": str(uuid4()),
            "role": "supporter",
        }
    ]
    return x


def test_carry_and_invalidation(tmp_path):
    x = case()
    x["evidence"][0]["quote"] = "我同意帮你引荐采购经理"
    x["control"] = dict(
        score=3, reason="已核实原评审条件", evidence_ids=[x["evidence"][0]["id"]]
    )
    history = "/api/pp-cycles/" + x["opportunity"]["id"]
    with client(tmp_path) as c:
        a = start(c, x)
        b = start(c, x)
        assert c.get(history).json() == []
        reply(c, a, dict(action="确认当前快照"))
        reply(c, b, dict(action="确认当前快照"), 409)
        assert len(c.get(history).json()) == 1
    with client(tmp_path, "other") as c:
        assert c.get(history).json() == []
    with client(tmp_path) as c:
        del x["control"]
        d = start(c, x)["state"]["delta"]
        assert d["unchanged"] and set(d["inherited"]) == {"C1", "P2"}
        x["evidence"][0]["version"] = 2
        d = start(c, x)["state"]["delta"]
        assert d["changed"] and not d["inherited"]
        x["opportunity"]["stage_version"] += 1
        assert start(c, x)["state"]["delta"]["scope_changed"]


def test_incremental_task(tmp_path):
    x = case()
    model = Model()
    with TestClient(
        create_app(tmp_path / "db", tmp_path / "cp", model_provider=model),
        headers={"X-Workbench": "local"},
    ) as c:
        first = reply(c, start(c, x), dict(action="确认当前快照"))
        selection = dict(selection="1 · V2 · 采购成本")
        plan = reply(c, first, selection)
        task = reply(
            c,
            plan,
            dict(
                action="确认并下发",
                title="确认成本",
                target="取得回复",
                criteria="收到回复",
            ),
        )
        old = task["state"]["task"]
        x["evidence_mode"] = "incremental"
        x["evidence"] = [
            {
                **x["evidence"][0],
                "id": str(uuid4()),
                "locator": "new",
                "quote": "我已确认采购成本明细",
                "occurred_at": "2026-11-19T12:00:00+08:00",
            }
        ]
        new = start(c, x)
        delta = new["state"]["delta"]
        assert delta["carried"] == 1 and len(delta["added"]) == 1
        assert len(delta["retained"]) == 2
        assert len(delta["reviews"]) == 2
        selected = reply(c, reply(c, new, dict(action="确认当前快照")), selection)
        assert selected["state"]["task"]["id"] == old["id"]
        assert selected["pending"][0]["node"] == "task_confirm"
        gap = reply(c, selected, dict(action="确认任务完成"))
        assert gap["pending"][0]["node"] == "gap_close"
        assert gap["state"]["gap_review"]["missing"]
        reply(c, gap, dict(action="确认关闭"), 422)
        more = reply(c, gap, dict(action="补充证据"))
        checked = reply(c, more, dict(evidence=x["evidence"]))
        closed = reply(c, checked, dict(action="确认关闭"))
        assert closed["state"]["gaps"][0]["state"] == "closed"
        count = len(model.ops)
        again = start(c, x)["state"]["delta"]
        assert len(again["closed"]) == 1 and not again["reviews"]
        assert len(model.ops) == count
