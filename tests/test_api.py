from __future__ import annotations

import logging

from fastapi.testclient import TestClient

from lead_agent.api import create_app


# 从 HTTP 入口验证任务提交、查询和人工审核的衔接。
def test_task_review_api(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    app = create_app(tmp_path / "agent.sqlite", tmp_path / "checkpoints.sqlite")
    with TestClient(app) as client:
        response = client.post(
            "/internal/lead-agent/tasks",
            headers={"Idempotency-Key": "task-api-1", "X-Trace-Id": "request-trace-1"},
            json={
                "tenant_id": "tenant-a",
                "target_profile": {
                    "industry": ["制造业", "物流"],
                    "regions": ["上海", "江苏"],
                },
            },
        )
        assert response.status_code == 202
        assert response.headers["X-Trace-Id"] == "request-trace-1"
        task_id = response.json()["task_id"]
        assert response.json()["status"] == "QUEUED"
        assert client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a"},
        ).json() == []

        replay_task = client.post(
            "/internal/lead-agent/tasks",
            headers={"Idempotency-Key": "task-api-1"},
            json={
                "tenant_id": "tenant-a",
                "target_profile": {
                    "industry": ["制造业", "物流"],
                    "regions": ["上海", "江苏"],
                },
            },
        )
        assert replay_task.status_code == 202
        assert replay_task.json()["task_id"] == task_id
        assert replay_task.json()["created"] is False

        conflict = client.post(
            "/internal/lead-agent/tasks",
            headers={"Idempotency-Key": "task-api-1"},
            json={"tenant_id": "tenant-a", "target_profile": {"industry": ["金融"]}},
        )
        assert conflict.status_code == 409

        result = client.app.state.agent.run_next_task(worker_id="api-test-worker")
        assert result["status"] == "WAITING_REVIEW"
        assert "request-trace-1" in caplog.text
        assert (
            client.app.state.agent.repository.get_task(task_id, "tenant-a")["trace_id"]
            == "request-trace-1"
        )
        items_response = client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a"},
        )
        assert items_response.status_code == 200
        item = items_response.json()[0]
        assert items_response.headers["X-Trace-Id"]

        filtered_items = client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={
                "tenant_id": "tenant-a",
                "min_score": 70,
                "industry": "制造业",
                "region": "上海",
                "status": "PENDING",
                "limit": 1,
            },
        )
        assert filtered_items.status_code == 200
        assert len(filtered_items.json()) == 1
        assert filtered_items.json()[0]["candidate"]["company_name"] == "示例智造科技有限公司"
        assert client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a", "risk_flag": "missing_evidence"},
        ).json() == []
        assert client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a", "min_score": 90, "max_score": 20},
        ).status_code == 422

        decision = client.post(
            f"/internal/lead-agent/review-items/{item['item_id']}/decision",
            headers={"Idempotency-Key": "api-approve-1"},
            json={
                "tenant_id": "tenant-a",
                "reviewer_id": "user-1",
                "decision": "approved",
                "expected_version": 0,
                "comment": "有效",
            },
        )
        assert decision.status_code == 200
        assert decision.json()["version"] == 1
        approved_items = client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a", "status": "APPROVED"},
        )
        assert [row["item_id"] for row in approved_items.json()] == [item["item_id"]]
        assert client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a"},
        ).json()[0]["opportunity_status"] == "SYNC_PENDING"
        assert client.app.state.agent.drain_crm_commands() == 1

        replay = client.post(
            f"/internal/lead-agent/review-items/{item['item_id']}/decision",
            headers={"Idempotency-Key": "api-approve-1"},
            json={
                "tenant_id": "tenant-a",
                "reviewer_id": "user-1",
                "decision": "approved",
                "expected_version": 0,
                "comment": "有效",
            },
        )
        assert replay.status_code == 200
        assert replay.json() == decision.json()


# 验证补查接口重复请求的幂等性及租户隔离。
def test_followup_review_is_idempotent_and_tenant_scoped(tmp_path):
    app = create_app(tmp_path / "agent.sqlite", tmp_path / "checkpoints.sqlite")
    with TestClient(app) as client:
        created = client.post(
            "/internal/lead-agent/tasks",
            headers={"Idempotency-Key": "followup-task"},
            json={"tenant_id": "tenant-a", "target_profile": {"industry": ["制造业"]}},
        )
        task_id = created.json()["task_id"]
        client.app.state.agent.run_next_task(worker_id="followup-api-worker")
        item = client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a"},
        ).json()[0]
        endpoint = f"/internal/lead-agent/review-items/{item['item_id']}/decision"
        headers = {"Idempotency-Key": "followup-decision"}
        body = {
            "tenant_id": "tenant-a",
            "reviewer_id": "reviewer-a",
            "decision": "need_more_data",
            "expected_version": 0,
            "requested_fields": ["employee_count"],
        }
        first = client.post(endpoint, headers=headers, json=body)
        replay = client.post(endpoint, headers=headers, json=body)
        cross_tenant = client.post(
            endpoint,
            headers={"Idempotency-Key": "cross-tenant-followup"},
            json={**body, "tenant_id": "tenant-b"},
        )

        assert first.status_code == 200
        assert first.json()["followup_task_id"]
        assert replay.json() == first.json()
        assert cross_tenant.status_code == 404
        assert client.app.state.agent.get_task(first.json()["followup_task_id"], "tenant-b") is None


# 验证合并接口的批准、驳回、并发冲突与跨租户访问处理。
def test_merge_request_api_confirmation_rejection_conflict_and_tenant_scope(tmp_path):
    app = create_app(tmp_path / "agent.sqlite", tmp_path / "checkpoints.sqlite")
    with TestClient(app) as client:
        created = client.post(
            "/internal/lead-agent/tasks",
            headers={"Idempotency-Key": "merge-task"},
            json={"tenant_id": "tenant-a", "target_profile": {"industry": ["制造业", "物流"]}},
        )
        task_id = created.json()["task_id"]
        client.app.state.agent.run_next_task(worker_id="merge-api-worker")
        items = client.get(
            f"/internal/lead-agent/tasks/{task_id}/review-items",
            params={"tenant_id": "tenant-a"},
        ).json()
        source, target = items
        review = client.post(
            f"/internal/lead-agent/review-items/{source['item_id']}/decision",
            headers={"Idempotency-Key": "merge-review"},
            json={
                "tenant_id": "tenant-a",
                "reviewer_id": "reviewer-a",
                "decision": "merge_duplicate",
                "expected_version": 0,
                "merge_target_opportunity_id": target["opportunity_id"],
            },
        )
        merge_id = review.json()["merge_request_id"]
        endpoint = f"/internal/lead-agent/merge-requests/{merge_id}/decision"
        confirm_body = {
            "tenant_id": "tenant-a",
            "reviewer_id": "reviewer-b",
            "decision": "confirm",
            "expected_version": 0,
        }
        confirmed = client.post(
            endpoint, headers={"Idempotency-Key": "merge-confirm"}, json=confirm_body
        )
        replay = client.post(
            endpoint, headers={"Idempotency-Key": "merge-confirm"}, json=confirm_body
        )
        stale = client.post(
            endpoint,
            headers={"Idempotency-Key": "merge-stale"},
            json={**confirm_body, "expected_version": 0, "decision": "reject"},
        )
        wrong_tenant = client.post(
            endpoint,
            headers={"Idempotency-Key": "merge-other-tenant"},
            json={**confirm_body, "tenant_id": "tenant-b"},
        )

        assert confirmed.status_code == 200
        assert confirmed.json()["status"] == "CONFIRMED"
        assert replay.json() == confirmed.json()
        assert stale.status_code == 409
        assert wrong_tenant.status_code == 404

        second_created = client.post(
            "/internal/lead-agent/tasks",
            headers={"Idempotency-Key": "merge-task-rejection"},
            json={"tenant_id": "tenant-c", "target_profile": {"industry": ["制造业", "物流"]}},
        )
        second_task_id = second_created.json()["task_id"]
        client.app.state.agent.run_next_task(worker_id="merge-reject-worker")
        second_items = client.get(
            f"/internal/lead-agent/tasks/{second_task_id}/review-items",
            params={"tenant_id": "tenant-c"},
        ).json()
        rejected_request = client.post(
            f"/internal/lead-agent/review-items/{second_items[0]['item_id']}/decision",
            headers={"Idempotency-Key": "merge-review-reject"},
            json={
                "tenant_id": "tenant-c",
                "reviewer_id": "reviewer-a",
                "decision": "merge_duplicate",
                "expected_version": 0,
                "merge_target_opportunity_id": second_items[1]["opportunity_id"],
            },
        )
        rejected_id = rejected_request.json()["merge_request_id"]
        rejected = client.post(
            f"/internal/lead-agent/merge-requests/{rejected_id}/decision",
            headers={"Idempotency-Key": "merge-reject"},
            json={
                "tenant_id": "tenant-c",
                "reviewer_id": "reviewer-b",
                "decision": "reject",
                "expected_version": 0,
            },
        )
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "REJECTED"
