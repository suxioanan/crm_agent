"""同一授权材料经工作台和正式入口执行，逐节点、逐条模型输入核对。"""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_cos_ppvvcc import Model
from test_production_mode import example, headers

from lead_agent.api import create_app
from lead_agent.flow_jobs import process_one
from lead_agent.production import create_runtime


class Recorder(Model):
    def __init__(self):
        super().__init__()
        self.requests = []

    def generate_structured(self, *, system_prompt, user_prompt, response_model):
        self.requests.append((system_prompt, user_prompt, response_model))
        return super().generate_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        )


def debug(tmp_path, monkeypatch, code, body):
    model = Recorder()
    with monkeypatch.context() as env:
        env.setenv("IS_MOCK", "true")
        with TestClient(
            create_app(
                tmp_path / "local.db", tmp_path / "local-cp.db", model_provider=model
            ),
            headers={"X-Workbench": "local"},
        ) as c:
            url = "/api/debug-agents/" + code
            meta = c.get(url).json()
            job = c.post(
                url + "/runs",
                json=dict(
                    inputs=body, request_id=str(uuid4()), revision=meta["revision"]
                ),
            )
            job.raise_for_status()
            assert process_one(c.app.state.agent)
            run = c.get(url + "/runs/" + job.json()["id"]).json()
            assert run["status"] in ("WAITING", "COMPLETED"), run.get("error")
            return model.requests, run


@pytest.mark.parametrize("op", ["ppvvcc", "task_review", "gap_review"])
def test_replay_parity(cfg, tmp_path, monkeypatch, op):
    body = example()
    body["operation"] = op
    if op != "ppvvcc":
        body["review"] = dict(
            target="成本确认", criteria="收到邮件", id="target", revision=1
        )
    prompts, web = debug(tmp_path, monkeypatch, "ppvvcc_replay", body)
    live = Recorder()
    with TestClient(create_runtime(cfg), headers=headers(cfg)) as c:
        job = c.post("/runs", json=body)
        job.raise_for_status()
        assert c.app.state.store.process_one(cfg, live)
        prod = c.get("/runs/" + job.json()["run_id"]).json()
    assert prod["status"] == web["status"] == "COMPLETED"
    output = prod["result"]
    assert output.pop("node_path") == [i["node"] for i in web["trace"]]
    assert output.pop("model_calls") == len(prompts) > 0
    assert output.pop("model") == live.model_name
    assert live.requests == prompts
    assert output == web["result"]["result"]
    if op == "ppvvcc":
        legacy_prompts, legacy = debug(tmp_path, monkeypatch, "ppvvcc", body["input"])
        assert legacy["status"] == "WAITING"
        assert legacy_prompts == prompts
        assert legacy["state"]["analysis"]["gaps"] == output["gaps"]
        assert legacy["state"]["analysis"]["dimensions"] == output["dimensions"]
        legacy_path = [i["node"] for i in legacy["trace"]]
        assert (
            legacy_path[legacy_path.index("identity") : legacy_path.index("dual") + 1]
            == [i["node"] for i in web["trace"]][1:-1]
        )


def test_replay_rejects_production_references(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("IS_MOCK", "true")
    with TestClient(
        create_app(tmp_path / "debug", tmp_path / "cp", model_provider=Recorder()),
        headers={"X-Workbench": "local"},
    ) as c:
        url = "/api/debug-agents/ppvvcc_replay"
        meta = c.get(url).json()
        assert len(meta["graph"]["examples"]) == 3
        for extra in [
            dict(wait_for_evidence=True),
            dict(
                confirmed_history={
                    "run_id": str(uuid4()),
                    "confirmation_id": "x",
                    "dimensions": ["P2"],
                }
            ),
        ]:
            reply = c.post(
                url + "/runs",
                json=dict(
                    inputs={**example(), **extra},
                    request_id=str(uuid4()),
                    revision=meta["revision"],
                ),
            )
            assert reply.status_code == 422


def test_manual_review_checks_new_window():
    from lead_agent.agents.ppvvcc_replay import example as sample
    from lead_agent.workroom_graph import review_window

    ctx = sample("ppvvcc")["input"]
    state = dict(context=ctx, audit={"holds": ["旧材料冲突"]})
    rows = ctx["evidence"]
    assert not review_window(state, rows)["audit"]["holds"]
    other = {**rows[0], "id": str(uuid4()), "role": "sales"}
    assert review_window(state, [*rows, other])["audit"]["holds"]
