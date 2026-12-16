"""真实 Worker 入口 + 跨进程可恢复的本地检查点，使用隔离数据库。"""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.flow_jobs import process_one
from lead_agent.ppvvcc import SAMPLE, now

BASE = "/api/ppvvcc/runs"


@pytest.fixture(autouse=True)
def legacy_start(monkeypatch):
    """仅为旧版恢复测试创建历史记录。"""
    monkeypatch.setenv("LEAD_AGENT_ALLOW_LEGACY_PP_START", "1")


def test_legacy_start_retired(tmp_path, monkeypatch):
    monkeypatch.delenv("LEAD_AGENT_ALLOW_LEGACY_PP_START")
    with client(tmp_path) as c:
        assert (
            c.post(BASE, json=dict(request_id=str(uuid4()), case=SAMPLE)).status_code
            == 410
        )


def client(tmp_path, provider=None):
    return TestClient(
        create_app(tmp_path / "pp.db", tmp_path / "saver.db", model_provider=provider),
        headers={"X-Workbench": "local"},
    )


def begin(c, case=SAMPLE):
    req = dict(request_id=str(uuid4()), case=case)
    res = c.post(BASE, json=req)
    assert res.status_code == 200, res.text
    assert c.post(BASE, json=req).json() == res.json()
    return BASE + "/" + res.json()["id"]


def work(c, path):
    assert process_one(c.app.state.agent)
    run = c.get(path).json()
    assert run["status"] in ("WAITING", "COMPLETED"), (
        run.get("error"),
        run["trace"][-1:],
    )
    return run


def resume(c, path, r, action, **kw):
    req = dict(checkpoint=r["checkpoint"], action=action, **kw)
    res = c.post(path + "/resume", json=req)
    assert res.status_code == 200, res.text
    assert c.post(path + "/resume", json=req).status_code == 409
    return work(c, path)


def reply(key, quote="我确认两栋试点，棚温不超过28℃，7月20日验收。", author="周总"):
    return dict(
        project=SAMPLE["project"], key=key, quote=quote, author=author, at=now()
    )


def test_closed_loop(tmp_path):
    with client(tmp_path) as c:
        g = c.get("/api/ppvvcc").json()
        assert len(g["nodes"]) == 12
        assert any(
            e["target"] == "collect" and e["source"] == "verify" for e in g["edges"]
        )
        p = begin(c)
        r = work(c, p)
        assert r["pending"]["plan"]["dimension"] == "P2"
        assert not r["calls"]
        assert c.get("/api/flow-jobs").json() == []
        r = resume(c, p, r, "revise", primary="P2", comment="约周总核实试点指标")
        assert r["pending"]["plan"]["version"] == 2
    with client(tmp_path) as c:
        r = resume(c, p, r, "approve")
        assert r["pending"]["node"] == "collect"
        task = r["pending"]["task"]
        r = resume(c, p, r, "submit", reply=reply("E4", "下周可以约"))
        assert r["pending"]["node"] == "collect" and r["pending"]["feedback"]
        assert (
            c.post(
                p + "/resume",
                json=dict(
                    checkpoint=r["checkpoint"], action="submit", reply=reply("E4")
                ),
            ).status_code
            == 409
        )
        r = resume(c, p, r, "submit", reply=reply("E5", author="陈工"))
        assert "本人" in r["pending"]["feedback"]
        r = resume(c, p, r, "submit", reply=reply("E6"))
        assert r["pending"]["node"] == "accept"
        r = resume(c, p, r, "reject", comment="请补签字版")
        assert r["pending"]["feedback"] == "请补签字版"
        r = resume(c, p, r, "submit", reply=reply("E7"))
        r = resume(c, p, r, "accept")
        assert r["result"]["closed"]["evidence"]["key"] == "E7"
        assert r["result"]["task"]["id"] == task["id"]
        assert "P2" not in r["result"]["remaining"]
        assert sum(t["node"] == "assess" for t in r["trace"]) == 1


class Stub:
    model_name = "stub"

    def __init__(self, invalid):
        self.invalid = invalid

    def generate_structured(self, **kw):
        return kw["response_model"](
            answer=[
                dict(
                    code=k,
                    score=2,
                    reason="演示",
                    refs=["bad" if self.invalid else "E1"],
                )
                for k in ["P1", "P2", "V1", "V2", "C1", "C2"]
            ]
        )


@pytest.mark.parametrize("invalid", [False, True])
def test_model(tmp_path, invalid):
    with client(tmp_path, Stub(invalid)) as c:
        p = begin(c, {**SAMPLE, "external": True})
        assert process_one(c.app.state.agent)
        r = c.get(p).json()
        assert len(r["calls"]) == 1 and "request" in r["trace"][1]["params"]
        if invalid:
            assert r["status"] == "FAILED" and "引用" in r["error"]
        else:
            assert r["status"] == "WAITING", r.get("error")
            r = resume(c, p, r, "stop")
            assert not r["result"]["task"] and len(r["calls"]) == 1


def test_no_gap_ends_without_waiting(tmp_path):
    case = {
        **SAMPLE,
        "evidence": [
            dict(
                key="E1",
                author="周总",
                at=now(),
                quote="棚里过热每月损失3000元。我确认两栋试点，棚温不超过28℃，7月20日验收。确认每月节省2000元。安排陈工负责对接，7月1日开会。",
            )
        ],
    }
    with client(tmp_path) as c:
        r = work(c, begin(c, case))
        assert r["result"]["remaining"] == [] and not r["result"]["task"]


def test_wrong_project_and_date(tmp_path):
    with client(tmp_path) as c:
        p = begin(c)
        r = resume(c, p, work(c, p), "approve")
        assert (
            c.post(
                p + "/resume",
                json=dict(
                    checkpoint=r["checkpoint"],
                    action="submit",
                    reply={**reply("a"), "project": "其他商机"},
                ),
            ).status_code
            == 422
        )
        r = resume(c, p, r, "submit", reply=reply("b", "我确认不超过28℃，2月31日验收"))
        assert r["pending"]["node"] == "collect"
        r = resume(
            c, p, r, "submit", reply={**reply("c"), "at": SAMPLE["evidence"][0]["at"]}
        )
        assert "时间" in r["pending"]["feedback"]


def test_input_guard(tmp_path):
    with client(tmp_path) as c:
        for case in [
            {**SAMPLE, "evidence": SAMPLE["evidence"] * 2},
            {**SAMPLE, "external": True},
        ]:
            assert c.post(
                BASE, json=dict(request_id=str(uuid4()), case=case)
            ).status_code in (409, 422)
        assert c.get(BASE).json() == []


def test_debug_directory(tmp_path):
    with client(tmp_path) as c:

        def directory():
            return {a["code"]: a for a in c.get("/api/debug-agents").json()}

        assert {"ppvvcc", "lead_discovery"} <= set(directory())
        assert "ppvvcc_v1" not in directory()
        assert directory()["ppvvcc"]["version"] == 2
        assert all(a["total"] == 0 and not a["latest"] for a in directory().values())
        begin(c)
        assert directory()["ppvvcc_v1"]["nodes"] == 12
        assert directory()["lead_discovery"]["total"] == 0
        assert (
            c.post("/api/runs", json={"profile": {"industry": ["物流"]}}).status_code
            == 202
        )
        assert all(
            directory()[code]["total"] == 1 and directory()[code]["latest"]
            for code in ("ppvvcc_v1", "lead_discovery")
        )
        assert directory()["lead_discovery"]["nodes"] == len(
            c.get("/api/workflow").json()["history"][0]["flow"]["nodes"]
        )


def test_itemized_failures(tmp_path):
    with client(tmp_path) as c:
        p = begin(c)
        r = resume(c, p, work(c, p), "approve")
        r = resume(c, p, r, "submit", reply=reply("R1", "下周可以约。", "陈工"))
        check = r["trace"][-1]["output"]["check"]
        assert {v["label"] for v in check["checks"] if not v["passed"]} == {
            "决策人本人",
            "明确同意",
            "温度上限",
            "验收事项",
            "验收日期",
        }
        assert all(v["reason"] for v in check["checks"])
        assert not r["calls"]
        r = resume(
            c,
            p,
            r,
            "submit",
            reply=reply("R2", "我确认不超过28℃，7月20日开会，月底验收。"),
        )
        assert (
            r["pending"]["node"] == "collect" and "验收日期" in r["pending"]["feedback"]
        )


class ReviewChat:
    """在 LangChain 的结构化模型边界模拟答复，不连接外部端点。"""

    def __init__(self, mode):
        self.mode = mode

    def with_structured_output(self, schema, **kwargs):
        self.schema = schema
        return self

    def invoke(self, messages):
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        assert isinstance(messages[0], SystemMessage) and isinstance(
            messages[1], HumanMessage
        )
        assert "原方案" in messages[1].content and "E4" in messages[1].content
        if self.mode == "timeout":
            raise TimeoutError()
        answer = dict(
            verdict="uncertain" if self.mode == "uncertain" else "affirmed",
            excerpt="虚构片段" if self.mode == "fiction" else "就按原方案执行",
            reason="指向本单方案",
            dates=[dict(source="E4", event="验收", raw="7月20日", normalized="07-20")],
            proposal_id="E9" if self.mode == "unknown" else "E4",
        )
        return dict(
            parsed=self.schema(answer=answer),
            raw=AIMessage(
                content="ok",
                usage_metadata=dict(input_tokens=50, output_tokens=12, total_tokens=62),
            ),
        )


@pytest.mark.parametrize(
    "mode",
    [
        "success",
        "unknown",
        "fiction",
        "timeout",
        "uncertain",
        "denied",
        "missing",
        "conflict",
    ],
)
def test_semantic_review(tmp_path, mode):
    from lead_agent.llm import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider(
        provider_name="test",
        api_key="",
        model_name="mock",
        base_url="http://localhost",
        chat_model=ReviewChat(mode),
    )
    proposal = dict(
        key="E4",
        author="陈工",
        at=now(),
        quote="原方案为两栋试点，棚温不超过28℃，7月20日验收。"
        if mode != "missing"
        else "原方案为两栋试点。",
    )
    case = {**SAMPLE, "evidence": [*SAMPLE["evidence"], proposal]}
    with client(tmp_path, provider) as c:
        p = begin(c, case)
        r = resume(c, p, work(c, p), "approve")
        quote = "就按原方案执行。"
        if mode == "denied":
            quote = "不同意就按原方案执行。"
        if mode == "conflict":
            quote += "棚温不超过30℃。"
        r = resume(c, p, r, "submit", semantic=True, reply=reply("R1", quote))
        check = r["trace"][-1]["output"]["check"]
        assert len(r["calls"]) == 1 and r["calls"][0]["node"] == "verify"
        assert "E4" in check["semantic"]["request"]
        if mode != "success":
            assert not check["eligible"] and r["pending"]["node"] == "collect"
            assert any(not v["passed"] for v in check["checks"])
        else:
            assert r["pending"]["node"] == "accept" and check["proposal"]["key"] == "E4"
            assert r["calls"][0]["input_tokens"] == 50
            r = resume(c, p, r, "accept")
            assert r["result"]["closed"]["proposal"]["key"] == "E4"
            assert len(r["calls"]) == 1


def test_legacy_review_preview_is_read_only(tmp_path):
    import json

    with client(tmp_path) as c:
        p = begin(c)
        r = resume(c, p, work(c, p), "approve")
        r = resume(c, p, r, "submit", reply=reply("R1", "下周可以约"))
        with c.app.state.agent.repository.connect() as db:
            last = r["trace"][-1]
            last["output"]["check"].pop("checks")
            db.execute(
                "UPDATE studio_step SET detail=? WHERE job_id=? AND seq=?",
                (json.dumps(last), r["id"], len(r["trace"])),
            )
        detail = c.get(p).json()
        assert (
            len([v for v in detail["review_preview"]["checks"] if not v["passed"]]) == 4
        )
        assert "checks" not in detail["trace"][-1]["output"]["check"]
        assert detail["checkpoint"] == r["checkpoint"] and not detail["calls"]
        assert (
            resume(c, p, detail, "submit", reply=reply("R2"))["pending"]["node"]
            == "accept"
        )


def test_complete_direct_evidence_does_not_depend_on_spurious_reference(monkeypatch):
    from lead_agent import pp_review

    monkeypatch.setattr(
        pp_review,
        "semantic",
        lambda *args: dict(
            analysis=dict(
                verdict="affirmed",
                excerpt="我确认",
                reason="客户明确确认",
                proposal_id="R1",
                dates=[
                    dict(source="R1", event="验收", raw="7月20日", normalized="07-20")
                ],
            )
        ),
    )
    task = dict(
        project=SAMPLE["project"], dimension="P2", issued=SAMPLE["evidence"][0]["at"]
    )
    result = pp_review.review(SAMPLE, task, reply("R1"), True, {})
    assert result["eligible"] and result["proposal"] is None


def test_model_cannot_use_budget_authority_as_acceptance():
    from lead_agent.ppvvcc import gap, validate

    draft = [
        dict(code=k, score=4, refs=["E2"], reason="预算权")
        for k in ["P1", "P2", "V1", "V2", "C1", "C2"]
    ]
    result = validate(dict(case=SAMPLE, draft=draft), {})
    for k in ["P2", "C1"]:
        d = result["dimensions"][k]
        assert d["draft_score"] == 4 and d["score"] == 2 and d["review_reason"]
        assert k in gap(result, {})["gaps"]
    assert draft[1]["score"] == 4
