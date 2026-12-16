"""手动运行的离线多进程回归测试，仅在临时 SQLite 库内生成样本。"""

import json
import os
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.flow_jobs import process_one
from lead_agent.settings import RuntimeSettings


def verify_settings(root):
    settings = RuntimeSettings.from_env()
    if (
        settings.database_url is not None
        or settings.db_path.parent != root
        or settings.checkpoint_path.parent != root
    ):
        raise RuntimeError("拒绝使用临时目录以外的数据库")


def consume(root):
    verify_settings(root)
    with TestClient(create_app()) as c:
        a = c.app.state.agent
        n = m = 0
        while True:
            studio = process_one(a)
            task = a.run_next_task("same-worker-name")
            if not studio and not task:
                break
            n += int(studio)
            if task:
                assert str(task["status"]) == "WAITING_REVIEW", task["status"]
                m += 1
        return n, m


def stress(root):
    os.environ.update(
        DB_TYPE="sqlite",
        LEAD_AGENT_DATABASE_URL="",
        DB_AUTO_INIT="true",
        LEAD_AGENT_DB_PATH=str(root / "agent.db"),
        LEAD_AGENT_CHECKPOINT_PATH=str(root / "checkpoints.db"),
        LEAD_AGENT_LLM_EXTRACTION_ENABLED="false",
        LEAD_AGENT_WORKBENCH_TENANT="stress-test",
    )
    verify_settings(root)
    with TestClient(create_app(), headers={"X-Workbench": "local"}) as c:
        agent = c.app.state.agent
        repo = agent.repository
        name = repo.engine.name
        f = dict(
            title="concurrency",
            nodes=[
                dict(
                    kind="START",
                    id="start",
                    title="input",
                    x=0,
                    y=0,
                    config={"inputs": "message"},
                ),
                dict(
                    kind="TOOL",
                    id="clean",
                    title="upper",
                    x=1,
                    y=1,
                    config={"tool": "uppercase", "text": "${start.message}", "key": ""},
                ),
                dict(
                    kind="END",
                    id="end",
                    title="output",
                    x=2,
                    y=2,
                    config={"result": "${clean.value}"},
                ),
            ],
            edges=[
                dict(source="start", target="clean"),
                dict(source="clean", target="end"),
            ],
        )
        fid = c.post("/api/flows/new/publish", json={"flow": f}).json()["id"]
        cases = [
            dict(inputs={"message": str(i) + "a"}, expected=str(i) + "A", match="exact")
            for i in range(30)
        ]
        suite = c.post(
            "/api/studio-assets/new",
            json=dict(
                title="concurrency", kind="suite", body=dict(cases=json.dumps(cases))
            ),
        ).json()["ref"]
        for _ in range(10):
            res = c.post(
                "/api/flow-runs/" + fid, json=dict(version=1, inputs={}, suite=suite)
            )
            res.raise_for_status()
        for i in range(12):
            c.post(
                "/api/runs", json={"profile": {"industry": ["物流"]}}
            ).raise_for_status()
        start = time.perf_counter()
        with ProcessPoolExecutor(max_workers=4) as pool:
            counts = list(pool.map(consume, [root] * 4, timeout=180))
        with repo.connect() as db:
            rows = db.execute(
                "SELECT status,payload,id FROM studio_job WHERE flow_id=?", (fid,)
            ).fetchall()
            hist = db.execute(
                "SELECT COUNT(*) AS n FROM studio_step s JOIN studio_job j ON s.job_id=j.id WHERE j.flow_id=?",
                (fid,),
            ).first()["n"]
            jobs = db.execute("SELECT status,attempts FROM task_queue").fetchall()
            assert all(
                r["attempts"] == 1 and r["status"] == "SUCCEEDED" for r in jobs
            ), [(x["status"], x["attempts"]) for x in jobs]
        assert len(rows) == 300 and hist == 900
        assert all(
            r["status"] == "COMPLETED"
            and json.loads(r["payload"])["evaluation"]["passed"]
            and not json.loads(r["payload"])["trace"]
            for r in rows
        )
        assert sum(x[0] for x in counts) == 300 and sum(x[1] for x in counts) == 12
        print(
            name,
            counts,
            "tasks",
            len(rows),
            hist,
            "seconds",
            round(time.perf_counter() - start, 1),
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        stress(Path(tmp))
