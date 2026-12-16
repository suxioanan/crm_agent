"""模拟 Go 的服务调用。仅提交合成数据和模拟确认回执，不访问 COS、ATL 或云客。"""

import time
from uuid import uuid4

import httpx

from lead_agent.settings import RuntimeSettings


def initial(tenant):
    op, contact = str(uuid4()), str(uuid4())
    return dict(
        tenant_id=tenant,
        subject_id="demo-sales",
        operation="ppvvcc",
        wait_for_evidence=True,
        snapshot_id="SNAP-001",
        snapshot_version=3,
        as_of="2025-12-15T10:00:00+08:00",
        input=dict(
            opportunity=dict(
                id=op,
                name="老场温控改造",
                customer_name="模拟养殖场",
                project_type="long",
                stage_key="recommend_solution",
                stage_version=2,
            ),
            primary_contact=dict(id=contact, name="陈工", verified=True),
            evidence=[
                dict(
                    id=str(uuid4()),
                    opportunity_id=op,
                    version=1,
                    source="wechat",
                    medium="text",
                    speaker="陈工",
                    role="supporter",
                    author_contact_id=contact,
                    quote="我愿意帮你引荐周总，安排你们见面。",
                    occurred_at="2025-12-14T09:00:00+08:00",
                )
            ],
        ),
    )


def supplement(req, prior, round_no):
    """上游携带完整的新授权快照。只有模拟采纳的 P2 原分具备继承资格。"""
    req.update(
        resume_token=prior["result"]["resume_token"],
        snapshot_id=f"SNAP-00{round_no + 1}",
        snapshot_version=3 + round_no,
        as_of=f"2025-12-{15 + round_no}T10:00:00+08:00",
    )
    if round_no == 1:
        if any(
            x["key"] == "P2" and x["score"] == 2 for x in prior["result"]["dimensions"]
        ):
            req["confirmed_history"] = dict(
                run_id=prior["run_id"],
                confirmation_id="SIMULATED-P2",
                dimensions=["P2"],
            )
        req.update(
            task=dict(
                id="T-01",
                revision=1,
                target="取得周总本人会面时间",
                criteria="周总本人书面确认具体会面时间",
            ),
            gap=dict(
                id="G-01",
                revision=1,
                target="确定两栋试点条件",
                criteria="周总本人书面确认两栋试点、棚温上限和验收日期",
            ),
        )
    rows = req["input"]["evidence"]
    rows.append(
        dict(
            id=str(uuid4()),
            opportunity_id=req["input"]["opportunity"]["id"],
            version=1,
            source="wechat",
            medium="text",
            speaker="周总",
            role="power_supporter",
            author_contact_id=str(uuid4())
            if round_no == 1
            else rows[-1]["author_contact_id"],
            quote="我确认12月17日上午9点和你们开会，试点标准另行讨论。"
            if round_no == 1
            else "我确认先做两栋试点，棚温不超过28℃，12月30日验收。",
            occurred_at=f"2025-12-{15 + round_no}T09:00:00+08:00",
        )
    )

    req["task"]["required_contact_id"] = rows[-1]["author_contact_id"]
    req["gap"]["required_contact_id"] = rows[-1]["author_contact_id"]


def post(client, req, prior):
    path = f"/runs/{prior['run_id']}/resume" if prior else "/runs"
    reply = client.post(path, headers={"X-Request-ID": str(uuid4())}, json=req)
    reply.raise_for_status()
    return reply.json()["run_id"]


def demo():
    cfg = RuntimeSettings.from_env(read_storage=False)
    if cfg.is_mock:
        raise SystemExit("请在 IS_MOCK=false 的隔离测试环境运行")
    req = initial(cfg.run_tenant)
    prior = None
    with httpx.Client(
        base_url=f"http://127.0.0.1:{cfg.port}",
        headers={"Authorization": "Bearer " + cfg.run_token},
        trust_env=False,
    ) as client:
        for n in range(3):
            if prior:
                supplement(req, prior, n)
            run = post(client, req, prior)
            print("run_id", run, flush=True)
            deadline = time.monotonic() + cfg.task_max_execution_seconds + 30
            while True:
                row = client.get("/runs/" + run).raise_for_status().json()
                if row["status"] not in ("QUEUED", "RUNNING"):
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("请按 run_id 核查 Worker 进度")
                time.sleep(1)
            if row["status"] == "FAILED":
                raise RuntimeError(row["error"])
            result = row["result"]
            print(
                row["thread_id"],
                row["status"],
                "继承",
                result.get("history", {}).get("inherited", []),
                {k: v["outcome"] for k, v in result["reviews"].items()},
                flush=True,
            )
            if row["status"] != "WAITING":
                break
            prior = row


if __name__ == "__main__":
    demo()
