"""COS V2 的评分边界与工作台恢复测试。"""

import json
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from lead_agent.agents.ppvvcc import WorkroomAgent
from lead_agent.api import create_app
from lead_agent.cos_workroom import SCALES, Case, alias_payload, snapshot, validate
from lead_agent.flow_jobs import process_one


def draft():
    return dict(
        dimensions=[
            dict(key=k, score=0, reason="已确认零档", evidence_ids=["E1"])
            for k in SCALES
        ],
        gaps=[],
    )


def test_scope_and_scores():
    case = deepcopy(WorkroomAgent.examples[0])
    row = case["evidence"][-1]
    key = row["id"] = str(uuid4())
    s = snapshot(case)
    _, s["refs"] = alias_payload(s["context"])
    s["raw"] = draft()
    dims = s["raw"]["dimensions"]
    assert validate(s)["total"] is None
    s["control"] = dict(score=3, reason="核实评审节点", evidence_ids=[key])
    assert validate(s)["total"] == 3
    dims[0]["score"] = 5
    assert validate(s)["analysis"]["dimensions"][0]["score"] is None
    dims[0].update(score=0, evidence_ids=[])
    assert validate(s)["analysis"]["dimensions"][0]["score"] is None
    for ids in [["E1", "E1"], ["E99"]]:
        dims[0].update(evidence_ids=ids)
        with pytest.raises(ValueError, match="P1"):
            validate(s)
    dims[0].update(score=6, evidence_ids=["E1"])
    with pytest.raises(ValueError):
        validate(s)
    dims[0].update(score=1, key="C1")
    with pytest.raises(ValueError, match="六个"):
        validate(s)
    for changes in [
        dict(active=False),
        dict(opportunity_id=str(uuid4())),
        dict(source="sales_template"),
    ]:
        with pytest.raises(ValueError):
            Case.model_validate({**case, "evidence": [{**row, **changes}]})


class Model:
    model_name = "fixture"

    def __init__(self):
        self.ops = []

    def generate_structured(self, *, system_prompt, user_prompt, response_model):
        req = json.loads(user_prompt)
        op = req["operation"]
        self.ops.append(op)
        if op == "ppvvcc_facts":
            obj = dict(
                events=[
                    dict(
                        ref="E1",
                        kind="blocker",
                        dimension="V2",
                        quote="成本未确认，不能启动",
                        topic=name,
                    )
                    for name in ("采购成本", "运营成本")
                ]
            )
        elif op == "ppvvcc_plan":
            obj = {}
            obj["gaps"] = [
                dict(
                    dimension="V2",
                    title=name,
                    reason="成本口径不清",
                    target="取得客户认可",
                    criteria="核实明细",
                    evidence_ids=["E1"],
                )
                for name in ["采购成本", "运营成本"]
            ]
        else:
            obj = dict(
                outcome="ready_for_confirmation",
                summary="已取得确认",
                matched_evidence_ids=["E1"],
            )
            if op == "gap_review" and self.ops.count(op) == 1:
                obj["missing"] = ["尚缺成本明细"]
        return response_model.model_validate(obj)


def test_workroom(tmp_path):
    model = Model()
    with TestClient(
        create_app(tmp_path / "biz.db", tmp_path / "cp.db", model_provider=model),
        headers={"X-Workbench": "local"},
    ) as c:
        url = "/api/debug-agents/ppvvcc"
        meta = c.get(url).json()
        case = deepcopy(WorkroomAgent.examples[0])
        case["evidence"][-1]["quote"] = "采购及运营成本未确认，不能启动"
        fact = case["evidence"][0]
        fact["id"] = str(uuid4())
        job = c.post(
            url + "/runs",
            json=dict(inputs=case, revision=meta["revision"], request_id=str(uuid4())),
        )
        path = url + "/runs/" + job.json()["id"]

        def advance():
            assert process_one(c.app.state.agent)
            return c.get(path).json()

        data = advance()

        def reply(node, invalid=False, **answer):
            nonlocal data
            p = data["pending"][0]
            assert p["node"] == node
            res = c.post(
                path + "/resume",
                json=dict(token=data["token"], answers={p["id"]: answer}),
            )
            if invalid:
                assert res.status_code == 422
                return
            res.raise_for_status()
            data = advance()

        reply("confirm", action="确认当前快照")
        assert data["state"]["gaps"][0]["is_primary"]
        reply("select", selection="2 · V2 · 运营成本")
        plan = dict(title="确认成本", target="取得书面答复", criteria="收到回复")
        reply("plan_edit", action="保存草稿", **plan)
        plan["criteria"] = "收到邮件"
        reply("plan_edit", action="确认并下发", **plan)
        assert data["state"]["task"]["source_revision"] == 2
        reply("feedback_form", choice="未完成", note="待回复")
        reply("feedback_form", choice="取得成果", note="已有回复")
        reply("evidence_form", invalid=True, evidence=[{**fact, "version": 2}])
        reply(
            "evidence_form",
            invalid=True,
            evidence=[{**fact, "opportunity_id": str(uuid4())}],
        )
        reply("evidence_form", evidence=[{**fact, "id": str(uuid4()), "role": "sales"}])
        reply("task_confirm", invalid=True, action="确认任务完成")
        reply("task_confirm", action="补充证据")
        reply("evidence_form", evidence=[fact])
        reply("task_confirm", action="确认任务完成")
        assert data["state"]["task"]["state"] == "done"
        assert data["state"]["gaps"][1]["state"] == "open"
        reply("gap_close", invalid=True, action="确认关闭")
        reply("gap_close", action="补充证据")
        reply("evidence_form", evidence=[fact])
        reply("gap_close", action="确认关闭")
        reply("select", selection="保留开放项并结束调试")
        assert data["status"] == "COMPLETED"
        a, b = data["result"]["result"]["gaps"]
        assert a["is_primary"] and b["state"] == "closed"
        assert model.ops == [
            "ppvvcc_facts",
            "ppvvcc_plan",
            "task_review",
            "task_review",
            "gap_review",
            "gap_review",
        ]
