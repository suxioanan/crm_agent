"""通用 Agent 执行、恢复和隔离，不请求外部模型。"""

from uuid import uuid4

from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.flow_jobs import process_one

BASE = "/api/debug-agents/quote_review"


def client(root, tenant="a"):
    return TestClient(
        create_app(root / "data.db", root / "cp.db", workbench_tenant=tenant),
        headers={"X-Workbench": "local"},
    )


def submit(c, level="重点"):
    spec = c.get(BASE).json()
    assert spec["page"] == "generic" and spec["nodes"] == 3
    body = dict(
        revision=spec["revision"],
        request_id=str(uuid4()),
        inputs={**spec["graph"]["sample"], "level": level},
    )
    res = c.post(BASE + "/runs", json=body)
    assert res.status_code == 202, res.text
    assert c.post(BASE + "/runs", json=body).json() == res.json()
    return BASE + "/runs/" + res.json()["id"]


def consume(c, path):
    assert process_one(c.app.state.agent)
    r = c.get(path).json()
    assert r["status"] in ("COMPLETED", "WAITING"), r.get("error")
    return r


def test_branch(tmp_path):
    with client(tmp_path) as c:
        path = submit(c, "普通")
        r = consume(c, path)
        assert r["result"] == {
            "total": 7200,
            "outcome": "已生成常规报价草稿",
            "advice": None,
        }
        assert [s["node"] for s in r["trace"]] == ["calculate", "standard"]
        assert r["trace"][1]["checkpoint"]["values"]["total"] == 7200
        assert c.get("/api/flow-jobs").json() == []
        assert c.get("/api/flow-jobs/" + r["id"]).status_code == 404
        assert not process_one(c.app.state.agent)
    with client(tmp_path, "b") as c:
        assert c.get(path).status_code == 404 and c.get(BASE + "/runs").json() == []


def test_resume(tmp_path):
    with client(tmp_path) as c:
        path = submit(c)
        r = consume(c, path)
        assert r["status"] == "WAITING"
        p = r["pending"][0]
        assert p["schema"]["properties"]["decision"]["enum"] == ["同意", "退回"]
    with client(tmp_path) as c:
        body = dict(token=r["token"], answers={p["id"]: {"decision": "同意"}})
        assert c.post(path + "/resume", json=body).status_code == 422
        body["answers"][p["id"]]["comment"] = "复核通过"
        assert c.post(path + "/resume", json=body).status_code == 202
        assert c.post(path + "/resume", json=body).status_code == 409
        after = consume(c, path)
        assert after["result"]["outcome"] == "同意 · 复核通过"
        assert [s["node"] for s in after["trace"]] == ["calculate", "review", "review"]


def test_python_file_only(tmp_path, monkeypatch):
    """模拟安装未知编码的单文件插件，前端消费的目录、定义和 Worker 均无需预先了解编码。"""
    import lead_agent.agents as package

    module = tmp_path / "demo_plugin.py"
    module.write_text(
        """
from typing import TypedDict
from pydantic import BaseModel
from langgraph.graph import StateGraph,START,END
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from lead_agent.agent_registry import register_agent,BaseAgent

class Input(BaseModel):
    question:str

class State(TypedDict,total=False):
    question:str
    result:str

def respond(state):
    return {"result":FakeListChatModel(responses=["offline"]).invoke(state["question"]).content}

@register_agent(code="runtime_demo",name="Dynamic",input_schema=Input)
class Demo(BaseAgent):
    def build_graph(self):
        g=StateGraph(State)
        g.add_node("answer",respond)
        g.add_edge(START,"answer")
        g.add_edge("answer",END)
        return g
""",
        encoding="utf8",
    )
    monkeypatch.setattr(package, "__path__", [*package.__path__, str(tmp_path)])
    with client(tmp_path) as c:
        path = "/api/debug-agents/runtime_demo"
        assert any(
            a["code"] == "runtime_demo" for a in c.get("/api/debug-agents").json()
        )
        meta = c.get(path).json()
        assert meta["graph"]["nodes"][0]["id"] == "answer"
        body = dict(
            revision=meta["revision"],
            request_id=str(uuid4()),
            inputs={"question": "hello"},
        )
        res = c.post(path + "/runs", json=body)
        assert res.status_code == 202
        run = consume(c, path + "/runs/" + res.json()["id"])
        assert run["result"]["result"] == "offline"
        assert run["trace"][0]["calls"][0]["prompt"][0][0]["content"] == "hello"
        assert c.get(BASE + "/runs/" + run["id"]).status_code == 404
        assert (
            c.post(path + "/runs", json={**body, "revision": "old"}).status_code == 409
        )
        assert c.post(path + "/runs", json={**body, "inputs": {}}).status_code == 422
        assert (
            c.post(
                path + "/runs", json={**body, "inputs": {"question": "other"}}
            ).status_code
            == 409
        )


def test_duplicate_registration(tmp_path, monkeypatch):
    import pytest

    from lead_agent.agent_registry import discover

    folder = tmp_path / "shadow_plugins"
    folder.mkdir()
    (folder / "__init__.py").write_text("")
    for name in ("foo", "bar"):
        (folder / (name + ".py")).write_text("""
from lead_agent.agents.quote_review import QuoteAgent,Quote
from lead_agent.agent_registry import register_agent
@register_agent(code="duplicated",name="Demo",input_schema=Quote)
class Demo(QuoteAgent):
    pass
""")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ValueError, match="duplicated"):
        discover("shadow_plugins")


def test_quote_model_advice_keeps_total_and_human_pause(tmp_path):
    from unittest.mock import Mock

    from lead_agent.agents.quote_review import Advice

    with client(tmp_path) as c:
        model = Mock(model_name="demo")
        model.generate_structured.return_value = Advice(advice="复核运费")
        c.app.state.agent.model_provider = model
        path = submit(c)
        row = consume(c, path)
        assert "复核运费" in row["pending"][0]["value"]
        assert row["state"]["total"] == 7200
        c.post(
            path + "/resume",
            json={
                "token": row["token"],
                "answers": {
                    row["pending"][0]["id"]: {"decision": "同意", "comment": "已确认"}
                },
            },
        ).raise_for_status()
        assert consume(c, path)["result"]["advice"] == "复核运费"
        assert model.generate_structured.call_count == 1
