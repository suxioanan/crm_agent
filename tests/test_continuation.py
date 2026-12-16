"""正式服务通过 HTTP 跨请求补证，API 和 Worker 可重启。"""

import json
from copy import deepcopy
from uuid import uuid4

from fastapi.testclient import TestClient
from test_production_mode import example, headers

from lead_agent.api import create_app
from lead_agent.production import RunStore


class Provider:
    model_name = "test"

    def __init__(self):
        self.calls = []

    def generate_structured(self, *, user_prompt, response_model, **kw):
        request = json.loads(user_prompt)
        kind = request["operation"]
        evidence = request["input"]["evidence"]
        self.calls.append((kind, [r["quote"] for r in evidence]))
        if kind == "ppvvcc_facts":
            # 模拟下一轮模型未再次提取旧事实，验证实际继承。
            if len(evidence) == 1 and "引荐" in evidence[0]["quote"]:
                return response_model(
                    events=[
                        dict(
                            ref="E1",
                            quote=evidence[0]["quote"],
                            kind="introduction",
                            dimension="P2",
                            topic="引荐",
                        )
                    ]
                )
            return response_model(events=[])
        ready = kind == "task_review" or any("验收" in r["quote"] for r in evidence)
        return response_model(
            outcome="ready_for_confirmation" if ready else "needs_evidence",
            matched_evidence_ids=[r["id"] for r in evidence],
            summary="复检",
            dates=[
                dict(source=r["id"], event="验收", raw="12月30日", normalized="12-30")
                for r in evidence
                if "12月30日" in r["quote"]
            ],
            missing=[] if ready else ["缺验收日期"],
        )


def initial():
    req = example()
    req["wait_for_evidence"] = True
    req["input"]["evidence"][0]["quote"] = "我同意帮你引荐采购经理"
    return req


def start(api, settings, body, path="/runs", expected=202):
    r = api.post(path, json=body, headers=headers(settings))
    assert r.status_code == expected, r.text
    return r.json()


def process(api, settings, run, provider):
    worker = RunStore(settings.db_path, settings.db_options)
    try:
        assert worker.process_one(settings, provider)
    finally:
        worker.engine.dispose()
    info = api.get("/runs/" + run["run_id"]).json()
    assert info["status"] != "FAILED", info
    return info


def follow(body, info, quote="周三开会"):
    req = deepcopy(body)
    req.update(
        snapshot_version=info["snapshot_version"] + 1,
        snapshot_id=str(uuid4()),
        resume_token=info["result"]["resume_token"],
    )
    if req["operation"] == "ppvvcc":
        req.update(
            task=dict(id="T", revision=1, target="约见", criteria="时间"),
            gap=dict(id="G", revision=2, target="试点", criteria="验收日期"),
        )
        req.setdefault(
            "confirmed_history",
            dict(
                run_id=info["run_id"], confirmation_id="confirmed-1", dimensions=["P2"]
            ),
        )
    rows = req["input"]["evidence"]
    rows.append(
        {
            **rows[0],
            "id": str(uuid4()),
            "quote": quote,
            "occurred_at": f"2025-12-09T1{len(rows)}:00:00+08:00",
        }
    )
    return req


def test_real_interrupt_and_resume(cfg):
    provider = Provider()
    req = initial()
    with TestClient(create_app(), headers=headers(cfg)) as api:
        first = process(api, cfg, start(api, cfg, req), provider)
        assert first["status"] == "WAITING"
        assert first["result"]["dimensions"][1]["score"] == 2
        assert "_checkpoint" not in first
    with TestClient(create_app(), headers=headers(cfg)) as api:
        path = "/runs/" + first["run_id"] + "/resume"
        new = follow(req, first)
        key = headers(cfg)
        ack = api.post(path, json=new, headers=key)
        assert ack.status_code == 202, ack.text
        assert api.post(path, json=new, headers=key).json() == ack.json()
        start(api, cfg, new, path, 409)
        middle = process(api, cfg, ack.json(), provider)
        assert middle["status"] == "WAITING"
        assert middle["result"]["history"]["inherited"] == ["P2"]
        assert middle["result"]["dimensions"][1]["score"] == 2
        assert (
            middle["result"]["reviews"]["task_review"]["outcome"]
            == "ready_for_confirmation"
        )
        assert middle["result"]["reviews"]["gap_review"]["outcome"] == "needs_evidence"
        assert provider.calls[-1][1] == ["周三开会"]
    with TestClient(create_app(), headers=headers(cfg)) as api:
        nxt = follow(new, middle, "确认12月30日验收")
        path = "/runs/" + middle["run_id"] + "/resume"
        final = process(api, cfg, start(api, cfg, nxt, path), provider)
        assert final["status"] == "COMPLETED"
        assert final["thread_id"] == middle["thread_id"] == first["thread_id"]
        assert (
            final["result"]["proposal_only"] and "resume_token" not in final["result"]
        )
        assert len(provider.calls[-1][1]) == 2
        assert (
            api.get("/runs/" + first["run_id"]).json()["next_run_id"]
            == middle["run_id"]
        )


def test_guard_resume_and_inheritance(cfg):
    provider = Provider()
    req = initial()
    with TestClient(create_app(), headers=headers(cfg)) as api:
        first = process(api, cfg, start(api, cfg, req), provider)
        path = "/runs/" + first["run_id"] + "/resume"
        new = follow(req, first)
        for mod in [
            dict(subject_id="other"),
            dict(snapshot_version=3),
            dict(input=req["input"]),
            dict(resume_token=str(uuid4())),
            dict(confirmed_history={**new["confirmed_history"], "dimensions": ["C1"]}),
        ]:
            start(api, cfg, {**new, **mod}, path, 409)
        standalone = {
            k: v
            for k, v in new.items()
            if k not in ("resume_token", "task", "gap", "wait_for_evidence")
        }
        unconfirmed = process(
            api,
            cfg,
            start(
                api,
                cfg,
                {k: v for k, v in standalone.items() if k != "confirmed_history"},
            ),
            provider,
        )
        assert unconfirmed["result"]["dimensions"][1]["score"] is None
        revised = standalone["input"]["evidence"][0]
        revised.update(quote="不负责此项目")
        start(api, cfg, standalone, expected=409)
        revised.update(version=2)
        got = process(api, cfg, start(api, cfg, standalone), provider)
        assert got["result"]["history"]["reassessed"] == ["P2"]
        assert got["result"]["dimensions"][1]["score"] is None


def test_failed_resume_retry_and_revision(cfg):
    provider = Provider()
    req = initial()
    with TestClient(create_app(), headers=headers(cfg)) as api:
        first = process(api, cfg, start(api, cfg, req), provider)
        path = "/runs/" + first["run_id"] + "/resume"
        new = follow(req, first)
        run = start(api, cfg, new, path)
        from dataclasses import replace

        store = api.app.state.store
        assert store.process_one(replace(cfg, model_max_calls_per_task=1), provider)
        assert store.read(cfg.run_tenant, run["run_id"])["status"] == "FAILED"
        assert store.read(cfg.run_tenant, first["run_id"])["status"] == "WAITING"
        middle = process(api, cfg, start(api, cfg, new, path), provider)
        assert middle["status"] == "WAITING"
        path = "/runs/" + middle["run_id"] + "/resume"
        nxt = follow(new, middle, "同意验收")
        nxt["gap"]["revision"] += 1
        start(api, cfg, nxt, path, 409)
        nxt["gap"]["revision"] -= 1
        nxt["input"]["primary_contact"]["id"] = str(uuid4())
        start(api, cfg, nxt, path, 409)


def test_standalone_review(cfg):
    req = initial()
    req["operation"] = "gap_review"
    req["review"] = dict(id="G", revision=1, target="试点", criteria="验收日期")
    with TestClient(create_app(), headers=headers(cfg)) as api:
        info = process(api, cfg, start(api, cfg, req), Provider())
        assert info["status"] == "WAITING"
        more = follow(req, info, "同意验收")
        path = "/runs/" + info["run_id"] + "/resume"
        end = process(api, cfg, start(api, cfg, more, path), Provider())
        assert end["status"] == "WAITING"
        assert any("验收日期" in m for m in end["result"]["missing"])
        path = "/runs/" + end["run_id"] + "/resume"
        complete = follow(more, end, "确认12月30日验收")
        end = process(api, cfg, start(api, cfg, complete, path), Provider())
        assert end["result"]["verified_dates"]["验收"][0]["normalized"] == "12-30"
        assert end["status"] == "COMPLETED"
        assert end["result"]["outcome"] == "ready_for_confirmation"
        assert end["thread_id"] == info["thread_id"]


def test_remove_or_revoke_evidence(cfg):
    req = initial()
    with TestClient(create_app(), headers=headers(cfg)) as api:
        first = process(api, cfg, start(api, cfg, req), Provider())
        new = follow(req, first, "周三来开会")
        for item in ["resume_token", "task", "gap", "wait_for_evidence"]:
            del new[item]
        original = new["input"]["evidence"][0]
        for reason in ("原文撤销", "角色变化", "阶段变化", "证据删除"):
            data = deepcopy(new)
            if reason == "原文撤销":
                data["input"]["evidence"][-1]["quote"] = "撤销引荐"
            elif reason == "角色变化":
                data["input"]["evidence"][0].update(version=2, role="unknown")
            elif reason == "阶段变化":
                data["input"]["opportunity"]["stage_version"] += 1
            else:
                data["input"]["evidence"].remove(original)
            res = process(api, cfg, start(api, cfg, data), Provider())
            assert not res["result"]["history"]["inherited"]
            assert res["result"]["dimensions"][1]["score"] is None


def test_wrong_speaker_even_if_model_says_ready(cfg):
    req = initial()
    with TestClient(create_app(), headers=headers(cfg)) as api:
        first = process(api, cfg, start(api, cfg, req), Provider())
        new = follow(req, first, "同意验收")
        new["gap"]["required_contact_id"] = str(uuid4())
        path = "/runs/" + first["run_id"] + "/resume"
        child = process(api, cfg, start(api, cfg, new, path), Provider())
        assert child["status"] == "WAITING"
        assert child["result"]["reviews"]["gap_review"]["outcome"] == "needs_evidence"
        assert "指定联系人" in child["result"]["reviews"]["gap_review"]["missing"][-1]


def test_confirmed_history_new_thread_and_model_change(cfg):
    with TestClient(create_app(), headers=headers(cfg)) as api:
        req = initial()
        req["wait_for_evidence"] = False
        first = process(api, cfg, start(api, cfg, req), Provider())
        assert first["status"] == "COMPLETED"
        req.update(
            snapshot_version=4,
            snapshot_id="new",
            confirmed_history=dict(
                run_id=first["run_id"], confirmation_id="ack", dimensions=["P2"]
            ),
        )
        prior = req["input"]["evidence"][0]
        req["input"]["evidence"].append(
            {**prior, "id": str(uuid4()), "quote": "明天再沟通"}
        )
        second = process(api, cfg, start(api, cfg, req), Provider())
        assert second["thread_id"] != first["thread_id"]
        assert second["result"]["history"]["inherited"] == ["P2"]
        other = Provider()
        other.model_name = "new-model"
        updated = process(api, cfg, start(api, cfg, req), other)
        assert not updated["result"]["history"]["inherited"]
