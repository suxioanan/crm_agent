"""工作台端到端测试，在临时目录内执行真实的业务图。"""

import json

from fastapi.testclient import TestClient

from lead_agent.api import create_app
from lead_agent.database import open_checkpointer
from lead_agent.llm import ModelUsage, StructuredGeneration
from lead_agent.repository import AgentRepository
from lead_agent.service import AgentService


def application(tmp_path, provider=None):
    return create_app(
        tmp_path / "tasks.sqlite",
        tmp_path / "checkpoints.sqlite",
        model_provider=provider,
    )


# 模拟另外一个进程打开同一个业务库和检查点，不能借用 API 实例执行工作流。
def consume(tmp_path, provider=None, crm=None, source=None):
    repo = AgentRepository(tmp_path / "tasks.sqlite")
    try:
        with open_checkpointer(tmp_path / "checkpoints.sqlite", repo.engine) as saver:
            worker = AgentService(
                repo, saver, model_provider=provider, crm=crm, candidate_source=source
            )
            worker.drain_task_queue()
            worker.drain_crm_commands()
    finally:
        repo.engine.dispose()


# 本机前端的请求标记。
HEADERS = {"X-Workbench": "local"}
SAMPLE = {"profile": {"industry": ["制造业", "物流"]}}


# 等待人工审核期间重启，再逐条决定，检查历史可读且业务流程只恢复一次。
def test_workbench_persistent_review_and_trace(tmp_path):
    with TestClient(application(tmp_path)) as client:
        graph = client.get("/api/graph").json()
        assert len(graph["nodes"]) == 7
        assert all(n["id"] in n["code"] for n in graph["nodes"])
        assert client.get("/api/runs").json() == []
        run = client.post("/api/runs", json=SAMPLE, headers=HEADERS).json()["task_id"]
        assert client.get("/api/runs/" + run).json()["task"]["status"] == "QUEUED"
        consume(tmp_path)
        path = f"/api/runs/{run}"
        data = client.get(path).json()
        assert data["task"]["status"] == "WAITING_REVIEW"
        first, second = data["items"]
        trace = data["events"]
        assert trace[-1]["kind"] == "pause"
        assert trace[0]["input"]["task_id"] == run
        calls = next(e for e in trace if e.get("calls"))["calls"]
        assert all(x["preview"] and "response schema" in x["user"] for x in calls)
        assert data["task"]["model_call_count"] == 0
        stream = client.get(path + "/events", params={"after": trace[0]["id"]})
        payloads = [
            json.loads(s[6:])
            for s in stream.text.splitlines()
            if s.startswith("data: ")
        ]
        assert [e for e in payloads if "id" in e] == trace[1:]
    with TestClient(application(tmp_path), headers=HEADERS) as client:
        assert len(client.get("/api/runs").json()) == 1
        payload = {"version": 0, "decision": "approved"}
        url = path + "/review/" + first["item_id"]
        result = client.post(url, json=payload).json()
        assert result["task"]["status"] == "WAITING_REVIEW"
        assert (
            client.post(url, json={**payload, "decision": "rejected"}).status_code
            == 409
        )
        result = client.post(
            path + "/review/" + second["item_id"],
            json={"version": 0, "decision": "rejected"},
        ).json()
        assert result["task"]["status"] == "QUEUED"
        consume(tmp_path)
        result = client.get(path).json()
        assert result["task"]["status"] == "COMPLETED"
        assert any(i["crm_record_id"] for i in result["items"])
        assert any(e.get("output", {}).get("review_complete") for e in result["events"])


# 只有主动配置的模拟模型才会记录推理结果。验证本机调用隔离和过滤后空集合的路径。
def test_workbench_local_access(tmp_path):
    with TestClient(application(tmp_path)) as client:
        assert client.post("/api/runs", json=SAMPLE).status_code == 403
        assert (
            client.post(
                "/api/runs",
                headers={**HEADERS, "origin": "https://invalid.example"},
                json=SAMPLE,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/runs", headers=HEADERS, json={**SAMPLE, "model": True}
            ).status_code
            == 422
        )
        key = client.post(
            "/api/runs", headers=HEADERS, json={"profile": {"industry": ["金融"]}}
        ).json()["task_id"]
        consume(tmp_path)
        data = client.get("/api/runs/" + key).json()
        assert data["task"]["status"] == "COMPLETED" and data["items"] == []


# 通过模拟供应商验证实际调用时记录的 Prompt、用量与响应，无需外部密钥。
def test_workbench_explicit_model(tmp_path):
    class Provider:
        provider_name = "fixture"
        model_name = "fixture-model"

        def generate_structured_with_usage(self, *, response_model, **kwargs):
            return StructuredGeneration(
                output=response_model(
                    company_name="模拟企业",
                    normalized_name="模拟企业",
                    industry=["制造业"],
                    confidence=0.9,
                ),
                usage=ModelUsage(input_tokens=12, output_tokens=8, duration_ms=3),
            )

    with TestClient(application(tmp_path, Provider()), headers=HEADERS) as client:
        run = client.post("/api/runs", json={**SAMPLE, "model": True}).json()["task_id"]
        consume(tmp_path, Provider())
        data = client.get("/api/runs/" + run).json()
        assert data["task"]["model_call_count"] == 2
        assert data["task"]["model_input_tokens"] == 24
        calls = next(e for e in data["events"] if e.get("calls"))["calls"]
        assert calls[0]["output"]["company_name"] == "模拟企业"
        assert calls[0]["output_tokens"] == 8 and calls[0]["model"] == "fixture-model"
        with client.app.state.agent.repository.connect() as db:
            assert len(db.execute("SELECT * FROM agent_model_call").fetchall()) == 2
            prompts = db.execute("SELECT template FROM agent_prompt_version").fetchall()
            assert len(prompts) == 1 and "{source}" in prompts[0]["template"]


# 业务 API 创建的任务出现在本租户工作台。不能修改业务审核，也不能枚举其他租户记录。
def test_production_visibility_and_guard(tmp_path):
    with TestClient(application(tmp_path)) as c:
        endpoint = "/internal/lead-agent/tasks"

        def start(tenant):
            return c.post(
                endpoint,
                json={
                    "tenant_id": tenant,
                    "target_profile": SAMPLE["profile"],
                    "operator_id": "sales-a",
                },
                headers={"Idempotency-Key": "one", "X-Trace-Id": "trace-demo"},
            )

        assert start("__workbench__:fake").status_code == 422
        task = start("demo-tenant").json()["task_id"]
        assert start("demo-tenant").json()["task_id"] == task
        other = start("other").json()["task_id"]
        consume(tmp_path)
        assert [row["task_id"] for row in c.get("/api/runs").json()] == [task]
        assert c.get("/api/runs/" + other).status_code == 404
        assert c.get("/api/runs/" + other + "/events").status_code == 404
        path = "/api/runs/" + task
        data = c.get(path).json()
        assert (
            data["task"]["operator_id"] == "sales-a"
            and data["task"]["trace_id"] == "trace-demo"
        )
        assert data["task"]["execution_mode"] == "production"
        assert data["events"][-1]["kind"] == "pause"
        for item in data["items"]:
            assert (
                c.post(
                    path + "/review/" + item["item_id"],
                    headers=HEADERS,
                    json={"decision": "approved", "version": 0},
                ).status_code
                == 403
            )
            decision = c.post(
                "/internal/lead-agent/review-items/" + item["item_id"] + "/decision",
                headers={"Idempotency-Key": item["item_id"]},
                json={
                    "tenant_id": "demo-tenant",
                    "reviewer_id": "reviewer",
                    "decision": "approved",
                    "expected_version": 0,
                },
            )
            assert decision.status_code == 200
        assert c.get(path).json()["task"]["status"] == "QUEUED"
        consume(tmp_path)
        assert c.get(path).json()["task"]["status"] == "COMPLETED"


def test_debug_does_not_use_business_integrations(tmp_path):
    class Forbidden:
        def search(self, *args, **kwargs):
            raise AssertionError("business source accessed")

        def upsert(self, **kwargs):
            raise AssertionError("business CRM accessed")

    with TestClient(application(tmp_path), headers=HEADERS) as c:
        key = c.post("/api/runs", json=SAMPLE).json()["task_id"]
        path = "/api/runs/" + key
        consume(tmp_path, source=Forbidden())
        data = c.get(path).json()
        assert len(data["items"]) == 2
        namespace = data["events"][0]["input"]["tenant_id"]
        assert (
            c.get(
                "/internal/lead-agent/tasks/" + key, params={"tenant_id": namespace}
            ).status_code
            == 422
        )
        for item in data["items"]:
            assert (
                c.post(
                    path + "/review/" + item["item_id"],
                    json={"version": 0, "decision": "approved"},
                ).status_code
                == 200
            )
        consume(tmp_path, crm=Forbidden())
        assert c.get(path).json()["task"]["status"] == "COMPLETED"
