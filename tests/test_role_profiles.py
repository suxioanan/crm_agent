"""本地隔离库上的角色生命周期与真实 LangGraph 中断恢复。"""

import json
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from lead_agent import role_profiles
from lead_agent.agents.ppvvcc import WorkroomAgent
from lead_agent.api import create_app
from lead_agent.flow_jobs import process_one

BASE = "/api/debug-agents/ppvvcc"
ROLES = "/api/pp-roles"


class Model:
    model_name = "role-test"

    def generate_structured(self, *, user_prompt, response_model, **kw):
        req = json.loads(user_prompt)
        assert req["operation"] == "ppvvcc_facts"
        row = req["input"]["evidence"][0]
        kind, dim = ("pain", "P1") if "痛点" in row["quote"] else ("introduction", "P2")
        return response_model(
            events=[
                dict(
                    ref="E1",
                    quote=row["quote"],
                    kind=kind,
                    dimension=dim,
                    topic="核实需求",
                )
            ]
        )


def client(path, tenant="demo-tenant"):
    return TestClient(
        create_app(
            path / "db", path / "cp", model_provider=Model(), workbench_tenant=tenant
        ),
        headers={"X-Workbench": "local"},
    )


@pytest.fixture
def example():
    case = deepcopy(WorkroomAgent.examples[1])
    case["opportunity"].update(id=str(uuid4()), customer_id=str(uuid4()))
    case["primary_contact"]["id"] = str(uuid4())
    case["evidence"][0].update(
        identity_key="account-key",
        quote="我同意帮你引荐采购经理",
        role="unknown",
        locator="msg-1",
    )
    return case


def start(c, case):
    meta = c.get(BASE).json()
    launch = c.post(
        BASE + "/runs",
        json=dict(inputs=case, request_id=str(uuid4()), revision=meta["revision"]),
    )
    launch.raise_for_status()
    assert process_one(c.app.state.agent)
    row = c.get(BASE + "/runs/" + launch.json()["id"]).json()
    assert row["status"] == "WAITING", row.get("error")
    return row


def reply(c, data, answer, status=202):
    path = BASE + "/runs/" + data["id"]
    res = c.post(
        path + "/resume",
        json={"token": data["token"], "answers": {data["pending"][0]["id"]: answer}},
    )
    assert res.status_code == status, res.text
    if status == 202:
        assert process_one(c.app.state.agent)
        return c.get(path).json()


def record(case):
    op = case["opportunity"]
    return dict(
        action="confirm",
        expected_revision=0,
        opportunity_id=op["id"],
        customer_id=op["customer_id"],
        customer=op["customer_name"],
        title=op["name"],
        contact_id=case["primary_contact"]["id"],
        role="power_supporter",
        reason="已核对项目授权",
        identity_key="account-key",
        valid_from="2026-01-01T00:00:00Z",
    )


def test_review_persists_restart_and_revoke(tmp_path, example):
    with client(tmp_path) as c:
        first = start(c, example)
        pending = c.get(ROLES).json()[0]
        assert pending["status"] == "pending"
        replay = start(c, example)
        assert replay["state"]["memory"]["profiles"]["previous"]
        assert c.get(ROLES).json() == [pending]
        check = reply(c, first, dict(action="复核业务角色"))
        reviewed = reply(
            c,
            check,
            dict(
                key="E1",
                outcome="确认支持者",
                contact=example["primary_contact"]["id"],
                reason="项目组核对本人",
            ),
        )
        assert reviewed["state"]["verification"]["verified"]["P2"] == 2
        reply(c, replay, dict(action="确认当前快照"), 409)
        reply(c, reviewed, dict(action="确认当前快照"))
    with client(tmp_path) as c:
        example["opportunity"]["stage_version"] += 1
        row = start(c, example)
        assert row["state"]["memory"]["profiles"]["hits"][0]["revision"] == 2
        assert row["state"]["verification"]["verified"]["P2"] == 2
        path = ROLES + "/" + pending["profile_id"]
        change = dict(action="revoke", expected_revision=2, reason="离开采购项目")
        assert c.post(path, json=change).status_code == 200
        assert c.post(path, json=change).status_code == 409
        reply(c, row, dict(action="确认当前快照"), 409)
        assert [x["status"] for x in c.get(path).json()] == [
            "revoked",
            "confirmed",
            "pending",
        ]
        later = start(c, example)
        assert not later["state"]["memory"]["profiles"]["hits"]
        assert not later["state"]["verification"]["roles"]
        assert later["state"]["verification"]["verified"]["P2"] is None
        assert len(c.get(path).json()) == 3


def test_cross_opportunity_and_tenant(tmp_path, example):
    with client(tmp_path) as c:
        saved = c.post(ROLES, json=record(example))
        saved.raise_for_status()
        profile = saved.json()
        path = ROLES + "/" + profile["profile_id"]
        case = deepcopy(example)
        case["opportunity"]["id"] = str(uuid4())
        case["evidence"][0]["quote"] = "我们的痛点是经常错发"
        row = start(c, case)["state"]
        assert row["memory"]["profiles"]["hints"][0]["role"] == "power_supporter"
        assert row["context"]["evidence"][0]["role"] == "unknown"
        assert row["verification"]["pending"]["P1"]["score"] == 2
        assert row["verification"]["verified"]["P1"] is None
        case["opportunity"]["customer_id"] = str(uuid4())
        assert not start(c, case)["state"]["memory"]["profiles"]["hints"]
        update = dict(
            action="change",
            expected_revision=1,
            role="supporter",
            contact_id=profile["contact_id"],
            reason="签约权限调整",
            valid_from="2026-01-01T00:00:00Z",
        )
        assert c.post(path, json=update).json()["revision"] == 2
        assert (
            start(c, example)["state"]["context"]["evidence"][0]["role"] == "supporter"
        )
        assert (
            c.post(
                path,
                json={
                    **update,
                    "expected_revision": 2,
                    "valid_to": "2020-01-01T00:00:00Z",
                },
            ).status_code
            == 422
        )
    with client(tmp_path, "other") as c:
        assert c.get(path).json() == []
        assert not start(c, example)["state"]["memory"]["profiles"]["hits"]


def test_no_retroactive_role(tmp_path, example):
    with client(tmp_path) as c:
        c.post(ROLES, json=record(example)).raise_for_status()
        example["as_of"] = "2026-11-14T00:00:00Z"
        state = start(c, example)["state"]
        assert not state["memory"]["profiles"]["hits"]
        assert state["verification"]["verified"]["P2"] is None


def test_expiry():
    p = dict(
        status="confirmed",
        valid_from="2026-01-01T00:00:00Z",
        valid_to="2026-02-01T00:00:00Z",
    )
    assert role_profiles.active(p, role_profiles.dt(p["valid_from"]))
    assert not role_profiles.active(p, role_profiles.dt(p["valid_to"]))


def test_no_stable_opportunity(tmp_path, example):
    example["opportunity"].pop("id")
    with client(tmp_path) as c:
        start(c, example)
        assert not c.get(ROLES).json()
