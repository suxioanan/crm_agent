"""PPVVCC P0 边界测试，仅使用合成证据。"""

from copy import deepcopy

import pytest

from lead_agent import workroom_rules as rules
from lead_agent.agents.ppvvcc import WorkroomAgent
from lead_agent.cos_workroom import Case, alias_payload, snapshot


@pytest.mark.parametrize(
    "d,kind,role,text,expected",
    [
        ("P2", "participation", "unknown", "我参加审批会议", None),
        ("P2", "participation", "sales", "我参加审批会议", None),
        ("P2", "participation", "power_supporter", "我参加审批会议", 3),
        ("P2", "participation", "power_supporter", "请帮忙向老板汇报", None),
        ("P2", "approval", "power_supporter", "听说已批准签署合同", None),
        ("P2", "approval", "power_supporter", "我批准签署合同", 5),
        ("P2", "candidate", "sales", "采购由负责人拍板", 1),
        ("P2", "introduction", "supporter", "我同意帮忙引荐采购经理", 2),
        ("P2", "joint_plan", "power_supporter", "我同意评估计划", 4),
        ("P1", "cause", "supporter", "经常错发，因为库存不同步", 3),
        ("P1", "pain", "supporter", "库存不同步", 2),
        ("V1", "solution", "supporter", "感觉还行", None),
        ("V1", "solution", "supporter", "我确认采用这份方案", 3),
        ("V2", "loss", "supporter", "完成率提高了", None),
        ("V2", "loss", "supporter", "我确认上月返工成本是三万元", 2),
        ("V2", "loss", "power_supporter", "上月返工成本是三万元", 3),
        ("C2", "letter", "supporter", "我同意", None),
        ("C2", "letter", "supporter", "我认可沟通共识函", 1),
        ("C2", "process", "power_supporter", "评估流程由招采处发起", 2),
        ("C2", "last_gate", "power_supporter", "已通过最终评审", 5),
        ("C1", "control", "power_supporter", "已通过最终评审", None),
    ],
)
def test_levels(d, kind, role, text, expected):
    event = dict(dimension=d, kind=kind, quote=text)
    row = dict(role=role, quote=text, source="wecom")
    assert rules.grade(event, row) == expected
    if kind in ("solution", "introduction"):
        assert rules.grade(event, {**row, "source": "phone"}) is None
    if kind == "loss" and expected == 2:
        assert rules.grade(event, {**row, "source": "meeting"}) == 1


def analyze(case, events):
    s = Case.model_validate(case).model_dump(mode="json")
    s.update(snapshot(s))
    s.update(rules.coverage(s))
    s["events"] = events
    _, s["refs"] = alias_payload(s["context"])
    s.update(rules.timeline(s))
    s.update(rules.score(s))
    s.update(rules.propose(None, s))
    s.update(rules.review_draft(s))
    return s


def test_timeline():
    case = deepcopy(WorkroomAgent.examples[0])
    old, change, final = case["evidence"]
    old["quote"] = "订货 35 套"
    change["quote"] = "算错了，可能多算两套"
    final["quote"] = "最终确认 34 套"
    case.update(evidence=[change], history=[old])
    s = analyze(case, [])
    assert s["audit"]["history"] == 1
    assert len(s["analysis"]["gaps"]) == 1
    gap = s["analysis"]["gaps"][0]
    assert (
        len(gap["evidence_ids"]) == 2
        and "35" in gap["target"]
        and "33" not in gap["target"]
    )
    case["evidence"].append(final)
    s = analyze(case, [])
    assert s["audit"]["superseded"] == ["E2"]
    assert not s["analysis"]["gaps"]


def test_scope_history():
    case = deepcopy(WorkroomAgent.examples[1])
    case["opportunity"].update(project_type="quick", product="装配件")
    assert Case.model_validate(case).opportunity.project_type == "quick"
    for values in [
        {"product": "液压件"},
        {"project_name": "其他项目"},
        {"customer_name": "另一客户"},
    ]:
        with pytest.raises(ValueError, match="不一致"):
            Case.model_validate(
                {**case, "history": [{**case["evidence"][0], **values}]}
            )
    with pytest.raises(ValueError, match="截止"):
        Case.model_validate({**case, "as_of": "2020-01-01T00:00:00Z"})
    with pytest.raises(ValueError, match="50"):
        Case.model_validate({**case, "history": case["evidence"] * 50})


def test_missing_or_fake_evidence_never_opens_gap():
    case = deepcopy(WorkroomAgent.examples[1])
    row = case["evidence"][0]
    row.update(role="sales", quote="本周五开会讨论后给我答复。")
    events = [
        dict(
            kind="blocker",
            topic="没人审批",
            dimension="P2",
            quote="不能审批",
            ref="E1",
            prior="",
        ),
        dict(
            kind="risk",
            topic="角色不明",
            dimension="P2",
            quote=row["quote"],
            ref="E1",
            prior="",
        ),
    ]
    s = analyze(case, events)
    assert s["audit"]["excluded"] and s["audit"]["followups"] and s["audit"]["risks"]
    assert not s["analysis"]["gaps"]
    case["primary_contact"]["verified"] = False
    assert analyze(case, [])["audit"]["holds"]


def test_confirm_blocked(tmp_path):
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from lead_agent.api import create_app
    from lead_agent.flow_jobs import process_one

    class Empty:
        model_name = "fixture"

        def generate_structured(self, *, response_model, **kwargs):
            return response_model(events=[])

    with TestClient(
        create_app(tmp_path / "a.db", tmp_path / "b.db", model_provider=Empty()),
        headers={"X-Workbench": "local"},
    ) as c:
        url = "/api/debug-agents/ppvvcc"
        case = deepcopy(WorkroomAgent.examples[1])
        case["primary_contact"]["verified"] = False
        meta = c.get(url).json()
        job = c.post(
            url + "/runs",
            json=dict(request_id=str(uuid4()), revision=meta["revision"], inputs=case),
        ).json()
        assert process_one(c.app.state.agent)
        path = url + "/runs/" + job["id"]
        data = c.get(path).json()
        item = data["pending"][0]
        assert item["value"]["audit"]["holds"]
        assert (
            c.post(
                path + "/resume",
                json=dict(
                    token=data["token"],
                    answers={item["id"]: {"action": "确认当前快照"}},
                ),
            ).status_code
            == 422
        )
