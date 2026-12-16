"""P2 合成用例，核实双轨隔离、角色边界和中断恢复。"""

import json
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from lead_agent import workroom_verification as v
from lead_agent.agents.ppvvcc import WorkroomAgent
from lead_agent.api import create_app
from lead_agent.flow_jobs import process_one


@pytest.mark.parametrize(
    "text",
    [
        "我司领导批准了合同",
        "请批准合同",
        "我没有批准合同",
        "我是审批人，尚未批准合同",
        "我只是转告他说已经批准合同",
        "如果我批准合同，需要什么手续？",
        "我是采购经理",
        "我先打定金",
        "今年预算上限是十万元",
        "我可以帮你引荐领导",
    ],
)
def test_no_implicit_authority(text):
    assert not any(
        role == "power_supporter" for _, _, role in v.signals(dict(quote=text))
    )


def test_power_signal():
    assert (
        v.signals(dict(quote="我是审批人，我已经批准采购合同签署。"))[0][2]
        == "power_supporter"
    )


def test_evidence_boundaries():
    base = dict(
        id=str(uuid4()),
        version=1,
        role="unknown",
        source="wechat",
        medium="text",
        quote="我批准签署合同",
    )
    rows = [
        dict(base, **kw)
        for kw in (
            dict(role="power_supporter"),
            {},
            dict(role="sales"),
            dict(medium="image"),
            dict(medium="call"),
            dict(medium="reply"),
            dict(quote="听说已经批准了"),
            {},
            {},
        )
    ]
    s = dict(
        memory=dict(mapping=[]),
        context=dict(evidence=rows),
        audit=dict(superseded=["E8"]),
        events=[],
        verified=[dict(ref="E9", kind="conflict")],
    )
    trust = v.trust(s)["trust"]
    assert "".join(t["level"] for t in trust.values()) == "ABCCCCCDD"
    s.update(trust=trust)
    assert [p["key"] for p in v.infer_roles(s)["proposals"]] == ["E2"]


def test_aliases_must_not_link_speakers():
    rows = [
        dict(speaker="采购经理", quote=text)
        for text in ("我先付定金", "我希望调整规格")
    ]
    s = dict(
        trust={"E1": {"level": "B"}, "E2": {"level": "B"}},
        context=dict(evidence=rows),
        verified=[],
    )
    assert [i["role"] for i in v.infer_roles(s)["proposals"]] == [None, None]
    for r in rows:
        r["identity_key"] = "同一账号"
    assert [i["role"] for i in v.infer_roles(s)["proposals"]] == ["supporter"]


class Model:
    model_name = "p2-test"

    def __init__(self):
        self.calls = 0

    def generate_structured(self, *, system_prompt, user_prompt, response_model):
        self.calls += 1
        req = json.loads(user_prompt)
        assert req["operation"] == "ppvvcc_facts"
        row = req["input"]["evidence"][0]
        return response_model(
            events=[
                dict(
                    kind="introduction",
                    dimension="P2",
                    quote=row["quote"],
                    topic="引荐",
                    ref="E1",
                )
            ]
        )


@pytest.mark.parametrize("action", ["驳回建议", "确认支持者"])
def test_review_resume(tmp_path, action):
    model = Model()
    with TestClient(
        create_app(
            tmp_path / "db.sqlite", tmp_path / "saver.sqlite", model_provider=model
        ),
        headers={"X-Workbench": "local"},
    ) as c:
        base = "/api/debug-agents/ppvvcc"
        meta = c.get(base).json()
        case = deepcopy(WorkroomAgent.examples[1])
        cid = str(uuid4())
        case["evidence"][0].update(
            quote="我愿意引荐采购负责人。", role="unknown", author_contact_id=cid
        )
        res = c.post(
            base + "/runs",
            json=dict(request_id=str(uuid4()), revision=meta["revision"], inputs=case),
        )
        path = base + "/runs/" + res.json()["id"]

        def work():
            assert process_one(c.app.state.agent)
            return c.get(path).json()

        def answer(data, a, status=202):
            r = c.post(
                path + "/resume",
                json={"token": data["token"], "answers": {data["pending"][0]["id"]: a}},
            )
            assert r.status_code == status, r.text

        start = work()
        p = start["pending"][0]
        assert p["node"] == "confirm"
        ver = p["value"]["verification"]
        assert ver["verified"]["P2"] is None and ver["pending"]["P2"]["score"] == 2
        assert not p["value"]["gaps"] and p["value"]["total"] is None
        answer(start, dict(action="复核业务角色"))
        review = work()
        assert review["pending"][0]["node"] == "role_review"
        a = dict(key="E1", outcome=action, contact=cid, reason="项目组核对本人回复")
        answer(review, {**a, "outcome": "确认权力支持者"}, 422)
        answer(review, {**a, "outcome": "确认支持者", "contact": str(uuid4())}, 422)
        answer(review, {**a, "reason": "-"}, 422)
        answer(review, {**a, "score": 5}, 422)
        answer(review, a)
        data = work()
        checked = data["pending"][0]["value"]["verification"]
        assert checked["pending"]["P2"] is None and not checked["roles"]
        assert checked["verified"]["P2"] == (2 if action == "确认支持者" else None)
        assert checked["decisions"][0]["evidence"][0]["version"] == 1
        assert model.calls == 1
        answer(data, dict(action="确认当前快照"))
        done = work()
        assert done["status"] == "COMPLETED"
        assert done["result"]["result"]["verification"] == checked
        assert not done["result"]["result"]["gaps"]
