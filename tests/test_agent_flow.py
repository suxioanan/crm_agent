from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import ValidationError

from lead_agent.crm import FakeCrmAdapter
from lead_agent.graph import build_discovery_graph
from lead_agent.models import ExtractedCandidateFacts, TaskStatus
from lead_agent.repository import AgentRepository, IdempotencyConflict, LeaseLost, ReviewConflict
from lead_agent.providers import FixtureCandidateSource
from lead_agent.service import AgentService, IncompatibleCheckpoint
from lead_agent.crm import CrmOutcomeUnknown


# 验证中途失败后从检查点恢复，并复用先前已成功抽取的企业事实。
def test_worker_retry_reuses_checkpoint_and_successful_extractions(tmp_path, profile):
    # 统计数据源调用，检查恢复流程是否重复搜索。
    class CountingSource(FixtureCandidateSource):
        # 初始化样本源与搜索计数。
        def __init__(self):
            super().__init__()
            # 本次测试累计执行的搜索次数。
            self.searches = 0

        # 记录调用后委托父类返回样本。
        def search(self, target_profile, max_results):
            self.searches += 1
            return super().search(target_profile, max_results)

    # 在指定调用注入一次故障，模拟同一批企业中途抽取失败。
    class FlakyProvider:
        # 测试供应商标识，满足 ModelProvider 协议中的服务标识要求。
        provider_name = "test"
        # 模拟模型名称，供调用记录区分模型版本。
        model_name = "test-model"

        # 初始化请求历史和一次性故障开关。
        def __init__(self):
            # 依次保存提示词，用于判断重试时重新处理了哪些企业。
            self.calls = []
            # 标记故障是否已经触发。
            self.failed = False

        # 第二次请求抛出一次异常，后续请求恢复正常。
        def generate_structured(self, *, system_prompt, user_prompt, response_model):
            self.calls.append(user_prompt)
            if len(self.calls) == 2 and not self.failed:
                # 关闭故障注入，允许 Worker 重试成功。
                self.failed = True
                raise RuntimeError("temporary model outage")
            return response_model(
                company_name="抽取企业", normalized_name="抽取企业",
                industry=["制造业"], location="上海", business_signals=[], confidence=0.9,
            )

    repository = AgentRepository(tmp_path / "agent.sqlite")
    source = CountingSource()
    provider = FlakyProvider()
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, candidate_source=source, model_provider=provider)
        task, _ = agent.enqueue_task("tenant-a", profile, "flaky-extraction")
        first = agent.run_next_task("worker-a")
        assert first["status"] == TaskStatus.QUEUED
        with repository.connect() as db:
            db.execute("UPDATE task_queue SET available_at = ? WHERE task_id = ?", (
                (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), task["task_id"]
            ))
        second = agent.run_next_task("worker-a")
        assert second["status"] == TaskStatus.WAITING_REVIEW
    assert source.searches == 1
    assert len(provider.calls) == 3
    assert repository.get_task(task["task_id"], "tenant-a")["model_call_count"] == 3


# 验证已超时的任务直接结束，避免继续消耗外部查询资源。
def test_task_deadline_is_terminal_without_source_call(tmp_path, profile):
    # 检测截止时间检查是否发生在搜索之前。
    class CountingSource(FixtureCandidateSource):
        # 初始化搜索次数，预期超时路径始终保持为零。
        def __init__(self):
            super().__init__()
            # 搜索接口被调用的累计次数。
            self.calls = 0

        # 任何搜索尝试都会留下计数，供超时断言检查。
        def search(self, target_profile, max_results):
            self.calls += 1
            return super().search(target_profile, max_results)

    repository = AgentRepository(tmp_path / "agent.sqlite")
    source = CountingSource()
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, candidate_source=source)
        task, _ = agent.enqueue_task("tenant-a", profile, "expired-task")
        with repository.connect() as db:
            db.execute("UPDATE tasks SET deadline_at = ? WHERE task_id = ?", (
                (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), task["task_id"]
            ))
        result = agent.run_next_task("worker-a")
    assert result["status"] == TaskStatus.FAILED
    assert repository.get_task_job(task["task_id"])["status"] == "FAILED"
    assert source.calls == 0


# 验证搜索期间取消任务时，后续抽取节点停止处理。
def test_cancel_during_search_stops_before_extraction(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")

    # 在查询过程中模拟用户发起取消。
    class CancellingSource(FixtureCandidateSource):
        # 在返回搜索结果前写入取消请求。
        def search(self, target_profile, max_results):
            repository.request_cancel(task["task_id"], "tenant-a")
            return super().search(target_profile, max_results)

    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, candidate_source=CancellingSource())
        task, _ = agent.enqueue_task("tenant-a", profile, "cancel-search")
        result = agent.run_next_task("worker-a")
    assert result["status"] == TaskStatus.CANCELLED
    assert repository.list_review_items(task["task_id"], "tenant-a") == []
    assert repository.get_task_job(task["task_id"])["status"] == "CANCELLED"


# 验证搜索失败与取消并发出现时优先取消，任务不会再次入队。
def test_cancel_during_failed_search_does_not_requeue(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")

    # 用于复现取消与搜索异常同时发生的场景。
    class FailingSource(FixtureCandidateSource):
        # 在搜索过程中取消任务并模拟数据源失败。
        def search(self, target_profile, max_results):
            repository.request_cancel(task["task_id"], "tenant-a")
            raise RuntimeError("temporary search failure")

    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, candidate_source=FailingSource())
        task, _ = agent.enqueue_task("tenant-a", profile, "cancel-search-failure")
        result = agent.run_next_task("worker-a")
    assert result["status"] == TaskStatus.CANCELLED
    assert repository.get_task_job(task["task_id"])["status"] == "CANCELLED"
    assert repository.claim_next_task("worker-b") is None


# 验证同一企业再次出现时保留历史审核快照和两次来源。
def test_repeated_company_keeps_old_review_snapshot_and_both_sources(tmp_path, profile):
    first_candidate = dict(FixtureCandidateSource().candidates[0])
    first_candidate["evidence"] = [dict(first_candidate["evidence"][0])]
    second_candidate = dict(first_candidate)
    second_candidate["company_name"] = "更新后的名称"
    second_candidate["evidence"] = [{
        **first_candidate["evidence"][0],
        "source_url": "https://smart-factory.example/news/new",
        "summary": "新证据", "observed_at": "2026-12-10T00:00:00Z",
    }]
    repository = AgentRepository(tmp_path / "agent.sqlite")
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, candidate_source=FixtureCandidateSource([first_candidate]))
        first_task = agent.create_task("tenant-a", profile)
        first_item = agent.list_review_items(first_task["task_id"], "tenant-a")[0]
        agent_with_update = AgentService(repository, saver, candidate_source=FixtureCandidateSource([second_candidate]))
        second_task = agent_with_update.create_task("tenant-a", profile)
        second_item = agent_with_update.list_review_items(second_task["task_id"], "tenant-a")[0]

    assert first_item["opportunity_id"] == second_item["opportunity_id"]
    assert repository.list_review_items(first_task["task_id"], "tenant-a")[0]["candidate"]["company_name"] == first_candidate["company_name"]
    assert second_item["candidate"]["company_name"] == "更新后的名称"
    with repository.connect() as db:
        sources = db.execute(
            "SELECT task_id, source_url FROM source_observations WHERE opportunity_id = ?",
            (first_item["opportunity_id"],),
        ).fetchall()
    assert {row["task_id"] for row in sources} == {first_task["task_id"], second_task["task_id"]}


# 验证同一企业多条资料先合并证据再调用模型，避免重复推理。
def test_duplicate_candidates_merge_evidence_before_model_calls(tmp_path, profile):
    original = dict(FixtureCandidateSource().candidates[0])
    duplicate = dict(original)
    duplicate["domain"] = "WWW.SMART-FACTORY.EXAMPLE."
    duplicate["website"] = "https://www.smart-factory.example/"
    duplicate["evidence"] = [{
        **original["evidence"][0],
        "source_url": "https://smart-factory.example/news/latest",
    }]

    # 通过调用次数检查企业去重是否发生在推理前。
    class CountingProvider:
        # 测试供应商标识，满足 ModelProvider 协议中的服务标识要求。
        provider_name = "test"
        # 模拟模型名称，供调用记录区分模型版本。
        model_name = "test-model"

        # 为当前测试清空模型请求统计。
        def __init__(self):
            # 实际发起的结构化抽取次数。
            self.calls = 0

        # 统计调用并返回符合目标类型的模拟企业事实。
        def generate_structured(self, *, system_prompt, user_prompt, response_model):
            self.calls += 1
            return response_model(
                company_name="示例智造科技有限公司", normalized_name="示例智造科技",
                industry=["制造业"], location="上海", business_signals=[], confidence=0.8,
            )

    provider = CountingProvider()
    repository = AgentRepository(tmp_path / "agent.sqlite")
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver,
                             candidate_source=FixtureCandidateSource([original, duplicate]),
                             model_provider=provider)
        task = agent.create_task("tenant-a", profile)
        item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    assert provider.calls == 1
    assert len(item["candidate"]["evidence"]) == 2


# 验证抽取结果采用模型事实，同时保留原始企业身份与证据。
def test_graph_extraction_uses_structured_model_facts_and_preserves_source_evidence(
    tmp_path, profile
):
    # 用可预测的模型结果区分原始资料和抽取后的字段。
    class StubModelProvider:
        # 测试供应商标识，满足 ModelProvider 协议中的服务标识要求。
        provider_name = "test"
        # 模拟模型名称，供调用记录区分模型版本。
        model_name = "test-model"

        # 初始化本次抽取的调用计数。
        def __init__(self):
            # 记录模型是否确实参与了图的执行。
            self.calls = 0

        # 按传入的响应类型构造固定事实，供下游比对。
        def generate_structured(self, *, system_prompt, user_prompt, response_model):
            self.calls += 1
            assert "untrusted data" in system_prompt
            assert "source record" in user_prompt
            assert response_model is ExtractedCandidateFacts
            return ExtractedCandidateFacts(
                company_name="结构化抽取企业",
                normalized_name="结构化抽取企业",
                industry=["制造业"],
                location="上海",
                business_signals=["有数字化建设信号"],
                confidence=0.91,
            )

    repository = AgentRepository(tmp_path / "agent.sqlite")
    provider = StubModelProvider()
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, model_provider=provider)
        task = agent.create_task("tenant-a", profile)
        items = agent.list_review_items(task["task_id"], "tenant-a")

    assert provider.calls == 2
    assert items[0]["candidate"]["company_name"] == "结构化抽取企业"
    candidate = items[0]["candidate"]
    assert candidate["domain"] in {
        "smart-factory.example",
        "logistics-network.example",
    }
    assert candidate["evidence"][0]["source_url"].startswith(
        f"https://{candidate['domain']}/"
    )


# 验证调用额度耗尽后停止重试，同时保留已发生的用量。
def test_model_call_budget_is_a_terminal_failure_and_records_usage(tmp_path, profile):
    # 模拟能够报告输入输出令牌数的模型服务。
    class UsageModelProvider:
        # 测试供应商标识，满足 ModelProvider 协议中的服务标识要求。
        provider_name = "test"
        # 模拟模型名称，供调用记录区分模型版本。
        model_name = "test-model"

        # 从零开始统计本次任务的实际调用。
        def __init__(self):
            # 检查是否有请求突破任务额度。
            self.calls = 0

        # 返回模拟事实和固定用量，使累计消耗可精确核对。
        def generate_structured_with_usage(self, *, system_prompt, user_prompt, response_model):
            from lead_agent.llm import ModelUsage, StructuredGeneration

            self.calls += 1
            return StructuredGeneration(
                output=ExtractedCandidateFacts(
                    company_name="企业",
                    normalized_name="企业",
                    industry=["制造业"],
                    location="上海",
                    business_signals=["扩建"],
                    confidence=0.8,
                ),
                usage=ModelUsage(input_tokens=11, output_tokens=6, duration_ms=4),
            )

    repository = AgentRepository(tmp_path / "agent.sqlite")
    provider = UsageModelProvider()
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(
            repository, saver, model_provider=provider, model_max_calls_per_task=1
        )
        task, _ = agent.enqueue_task("tenant-a", profile, "budget-test")
        result = agent.run_next_task(worker_id="budget-worker")

    persisted = agent.get_task(task["task_id"], "tenant-a")
    with repository.connect() as db:
        job = db.execute(
            "SELECT status, attempts FROM task_queue WHERE task_id = ?", (task["task_id"],)
        ).fetchone()
    assert result["status"] == TaskStatus.FAILED
    assert provider.calls == 1
    assert job["status"] == "FAILED"
    assert job["attempts"] == 1
    assert persisted["model_call_count"] == 1
    assert persisted["model_input_tokens"] == 11
    assert persisted["model_output_tokens"] == 6
    assert persisted["model_failed_calls"] == 0


# 验证请求失败仍计入调用次数，用量保留未知状态。
def test_failed_model_call_is_counted_with_unknown_usage(tmp_path, profile):
    # 模拟没有返回计费信息的模型故障。
    class FailingProvider:
        # 测试供应商标识，满足 ModelProvider 协议中的服务标识要求。
        provider_name = "test"
        # 模拟模型名称，供调用记录区分模型版本。
        model_name = "test-model"

        # 主动抛出异常，触发失败调用的统计路径。
        def generate_structured_with_usage(self, *, system_prompt, user_prompt, response_model):
            raise RuntimeError("provider unavailable")

    repository = AgentRepository(tmp_path / "agent.sqlite")
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, model_provider=FailingProvider())
        with pytest.raises(RuntimeError, match="provider unavailable"):
            agent.create_task("tenant-a", profile)

    with repository.connect() as db:
        row = db.execute(
            "SELECT model_call_count, model_failed_calls, model_usage_unknown_calls "
            "FROM tasks ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row["model_call_count"] == 1
    assert row["model_failed_calls"] == 1
    assert row["model_usage_unknown_calls"] == 1


# 验证样本工作流同时写入业务候选和执行检查点。
def test_fixture_graph_persists_candidates_and_checkpoint(agent, profile):
    task = agent.create_task("tenant-a", profile)
    items = agent.list_review_items(task["task_id"], "tenant-a")

    assert task["status"] == TaskStatus.WAITING_REVIEW
    assert len(items) == 2
    assert all(item["candidate"]["evidence"] for item in items)
    assert all(item["score"]["score"] >= 70 for item in items)
    snapshot = agent.graph.get_state(
        {"configurable": {"thread_id": task["task_id"]}}
    )
    assert snapshot.values["schema_version"] == 2
    assert snapshot.next == ("human_review",)
    assert len(snapshot.values["review_item_ids"]) == 2


# 验证重复提交批准请求可重放相同结果且不会重复写入。
def test_approval_writes_idempotently_and_replay_returns_same_result(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    decision = {
        "item_id": item["item_id"],
        "tenant_id": "tenant-a",
        "reviewer_id": "user-1",
        "decision": "approved",
        "comment": "符合目标客户画像",
        "expected_version": 0,
        "idempotency_key": "approve-once",
        "crm_action": "create_or_update",
    }

    first = agent.submit_review(**decision)
    second = agent.submit_review(**decision)
    commands = agent.repository.pending_crm_commands()
    assert len(agent.crm.records_by_key) == 0
    assert len(commands) == 1
    agent.process_crm_commands(item["item_id"])
    items = agent.list_review_items(task["task_id"], "tenant-a")

    assert first == second
    assert len(agent.crm.records_by_key) == 1
    assert len(agent.repository.pending_crm_commands()) == 0
    assert items[0]["opportunity_status"] == "SYNCED"
    assert agent.get_task(task["task_id"], "tenant-a")["status"] == TaskStatus.WAITING_REVIEW


# 验证最后一条审核决定提交前图始终暂停。
def test_graph_human_review_resumes_only_after_every_item_has_a_decision(agent, profile):
    task = agent.create_task("tenant-a", profile)
    task_id = task["task_id"]
    config = {"configurable": {"thread_id": task_id}}
    items = agent.list_review_items(task_id, "tenant-a")
    assert len(items) == 2
    assert agent.graph.get_state(config).next == ("human_review",)

    for item, decision in zip(items, ("approved", "rejected"), strict=True):
        agent.submit_review(
            item_id=item["item_id"],
            tenant_id="tenant-a",
            reviewer_id="reviewer-1",
            decision=decision,
            comment=None,
            expected_version=0,
            idempotency_key=f"graph-review-{decision}",
            crm_action="create_or_update" if decision == "approved" else None,
        )
        snapshot = agent.graph.get_state(config)
        if decision == "approved":
            assert snapshot.next == ("human_review",)
        else:
            assert snapshot.next == ()
            assert snapshot.values["review_complete"] is True

    assert agent.drain_crm_commands() == 1
    assert agent.get_task(task_id, "tenant-a")["status"] == TaskStatus.COMPLETED


# 验证重新构建服务后仍能从持久化的人工审核节点继续。
def test_human_review_resumes_after_service_recreation(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    checkpoint_path = tmp_path / "checkpoints.sqlite"
    with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        first_service = AgentService(repository, saver)
        task = first_service.create_task("tenant-a", profile)
        items = first_service.list_review_items(task["task_id"], "tenant-a")
        first_service.submit_review(
            item_id=items[0]["item_id"],
            tenant_id="tenant-a",
            reviewer_id="reviewer-1",
            decision="need_more_data",
            comment="补充最新经营信息",
            expected_version=0,
            idempotency_key="review-before-restart",
            crm_action=None,
            requested_fields=["employee_count"],
        )

    with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        restarted_service = AgentService(repository, saver)
        restarted_service.submit_review(
            item_id=items[1]["item_id"],
            tenant_id="tenant-a",
            reviewer_id="reviewer-2",
            decision="rejected",
            comment="不符合要求",
            expected_version=0,
            idempotency_key="review-after-restart",
            crm_action=None,
        )
        snapshot = restarted_service.graph.get_state(
            {"configurable": {"thread_id": task["task_id"]}}
        )

    assert snapshot.next == ()
    assert snapshot.values["review_complete"] is True


# 验证补资料操作创建指定企业的跟进任务。
def test_need_more_data_creates_company_targeted_followup_task(tmp_path, profile):
    # 区分普通企业搜索与单家企业补查的测试替身。
    class TrackingSource(FixtureCandidateSource):
        # 分别初始化广泛搜索计数和定向查询记录。
        def __init__(self):
            super().__init__()
            # 普通搜索次数，用来检测跟进任务是否错误触发全量搜索。
            self.search_calls = 0
            # 每次补查的企业域名与待补字段。
            self.enrich_calls = []

        # 统计普通搜索调用并沿用样本源行为。
        def search(self, target_profile, max_results):
            self.search_calls += 1
            return super().search(target_profile, max_results)

        # 记录目标企业和字段，便于断言审核条件正确传递。
        def enrich(self, target_profile, company_domain, requested_fields):
            self.enrich_calls.append((company_domain, requested_fields))
            return super().enrich(target_profile, company_domain, requested_fields)

    repository = AgentRepository(tmp_path / "agent.sqlite")
    source = TrackingSource()
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        agent = AgentService(repository, saver, candidate_source=source)
        task = agent.create_task("tenant-a", profile)
        item = agent.list_review_items(task["task_id"], "tenant-a")[0]
        result = agent.submit_review(
            item_id=item["item_id"],
            tenant_id="tenant-a",
            reviewer_id="reviewer-1",
            decision="need_more_data",
            comment="核实员工规模",
            expected_version=0,
            idempotency_key="request-followup",
            crm_action=None,
            requested_fields=["employee_count", "latest_funding"],
        )
        followup = agent.get_task(result["followup_task_id"], "tenant-a")
        assert followup["parent_task_id"] == task["task_id"]
        assert followup["parent_review_item_id"] == item["item_id"]
        assert followup["target_profile"]["target_company_domain"] == item["candidate"]["domain"]
        assert followup["target_profile"]["requested_fields"] == [
            "employee_count",
            "latest_funding",
        ]

        completed = agent.run_next_task(worker_id="followup-worker")
        assert completed["task_id"] == result["followup_task_id"]
        followup_items = agent.list_review_items(result["followup_task_id"], "tenant-a")

    assert source.search_calls == 1
    assert source.enrich_calls == [
        (item["candidate"]["domain"], ["employee_count", "latest_funding"])
    ]
    assert len(followup_items) == 1
    assert followup_items[0]["candidate"]["domain"] == item["candidate"]["domain"]


# 验证申请合并必须指定目标，且只有明确确认后才生效。
def test_merge_duplicate_requires_target_and_explicit_confirmation(agent, profile):
    task = agent.create_task("tenant-a", profile)
    items = agent.list_review_items(task["task_id"], "tenant-a")
    source_item, target_item = items

    with pytest.raises(ValueError, match="merge_target_opportunity_id is required"):
        agent.submit_review(
            item_id=source_item["item_id"],
            tenant_id="tenant-a",
            reviewer_id="reviewer-1",
            decision="merge_duplicate",
            comment=None,
            expected_version=0,
            idempotency_key="merge-missing-target",
            crm_action=None,
        )

    request = agent.submit_review(
        item_id=source_item["item_id"],
        tenant_id="tenant-a",
        reviewer_id="reviewer-1",
        decision="merge_duplicate",
        comment="同一家公司",
        expected_version=0,
        idempotency_key="merge-selected-target",
        crm_action=None,
        merge_target_opportunity_id=target_item["opportunity_id"],
    )
    assert request["merge_request_id"]
    pending = agent.list_review_items(task["task_id"], "tenant-a")
    source = next(row for row in pending if row["item_id"] == source_item["item_id"])
    assert source["merge_status"] == "PENDING"
    assert source["merge_target_opportunity_id"] == target_item["opportunity_id"]
    assert source["opportunity_status"] == "MERGE_DUPLICATE"

    confirmed = agent.decide_merge_request(
        merge_request_id=request["merge_request_id"],
        tenant_id="tenant-a",
        reviewer_id="reviewer-2",
        decision="confirm",
        comment="确认合并",
        expected_version=0,
        idempotency_key="merge-confirm-once",
    )
    replay = agent.decide_merge_request(
        merge_request_id=request["merge_request_id"],
        tenant_id="tenant-a",
        reviewer_id="reviewer-2",
        decision="confirm",
        comment="确认合并",
        expected_version=0,
        idempotency_key="merge-confirm-once",
    )
    assert confirmed == replay
    assert confirmed["status"] == "CONFIRMED"
    assert agent.get_task(task["task_id"], "tenant-a")["status"] == TaskStatus.WAITING_REVIEW
    resolved = agent.list_review_items(task["task_id"], "tenant-a")
    merged = next(row for row in resolved if row["item_id"] == source_item["item_id"])
    assert merged["review_status"] == "MERGED"
    assert merged["merged_into_opportunity_id"] == target_item["opportunity_id"]


# 验证旧版本审核和不同请求复用同一幂等键都会被拦截。
def test_stale_review_and_idempotency_key_reuse_are_rejected(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    decision = {
        "item_id": item["item_id"],
        "tenant_id": "tenant-a",
        "reviewer_id": "user-1",
        "decision": "rejected",
        "comment": None,
        "expected_version": 0,
        "idempotency_key": "review-once",
        "crm_action": None,
    }
    agent.submit_review(**decision)

    with pytest.raises(ReviewConflict):
        agent.submit_review(**{**decision, "idempotency_key": "review-twice"})
    with pytest.raises(IdempotencyConflict):
        agent.submit_review(**{**decision, "decision": "approved"})


# 验证持有其他租户的任务 ID 也无法越权读取。
def test_tenant_cannot_read_another_tenants_task(agent, profile):
    task = agent.create_task("tenant-a", profile)

    assert agent.get_task(task["task_id"], "tenant-b") is None
    assert agent.list_review_items(task["task_id"], "tenant-b") == []


# 验证同一幂等键多次写入只产生一份模拟 CRM 回执。
def test_fake_crm_returns_same_record_for_repeated_idempotency_key():
    crm = FakeCrmAdapter()
    candidate = {"company_name": "示例公司"}

    first = crm.upsert(idempotency_key="same-key", candidate=candidate)
    second = crm.upsert(idempotency_key="same-key", candidate=candidate)

    assert first == second
    assert len(crm.records_by_key) == 1
    assert crm.calls_by_key["same-key"] == 2


# 验证重新编译图后仍能读取原有执行进度。
def test_checkpoint_survives_graph_recompilation(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    repository.create_task("task-checkpoint", "tenant-a", profile)
    repository.set_task_status("task-checkpoint", TaskStatus.RUNNING)
    initial = {
        "task_id": "task-checkpoint",
        "tenant_id": "tenant-a",
        "target_profile": profile,
        "status": TaskStatus.RUNNING,
    }
    config = {"configurable": {"thread_id": "task-checkpoint"}}
    checkpoint_path = tmp_path / "persisted.sqlite"
    with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        first_graph = build_discovery_graph(repository, saver)
        first_graph.invoke(initial, config=config)
        saved = first_graph.get_state(config).values
        assert saved["review_item_ids"]

    with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        recovered_graph = build_discovery_graph(repository, saver)
        recovered = recovered_graph.get_state(config).values

    assert recovered["review_item_ids"] == saved["review_item_ids"]
    assert recovered["schema_version"] == 2


# 验证在保存审核项之前中断时可以从该节点继续执行。
def test_graph_resumes_after_interruption_before_persist_node(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    repository.create_task("task-resume", "tenant-a", profile)
    repository.set_task_status("task-resume", TaskStatus.RUNNING)
    initial = {
        "task_id": "task-resume",
        "tenant_id": "tenant-a",
        "target_profile": profile,
    }
    config = {"configurable": {"thread_id": "task-resume"}}
    checkpoint_path = tmp_path / "resume.sqlite"
    with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        interrupted_graph = build_discovery_graph(
            repository, saver, interrupt_before=["persist_review_items"]
        )
        interrupted_graph.invoke(initial, config=config)
        paused = interrupted_graph.get_state(config)
        assert paused.next == ("persist_review_items",)
        assert repository.list_review_items("task-resume", "tenant-a") == []

    with SqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        recovered_graph = build_discovery_graph(repository, saver)
        recovered_graph.invoke(None, config=config)
        recovered = recovered_graph.get_state(config)

    assert repository.get_task("task-resume", "tenant-a")["status"] == TaskStatus.WAITING_REVIEW
    assert len(repository.list_review_items("task-resume", "tenant-a")) == 2
    assert recovered.values["schema_version"] == 2


# 验证状态结构版本不兼容时拒绝恢复。
def test_checkpoint_schema_mismatch_is_rejected(agent, profile):
    task = agent.create_task("tenant-a", profile)
    config = {"configurable": {"thread_id": task["task_id"]}}
    agent.graph.update_state(config, {"schema_version": 999})
    agent.repository.set_task_status(task["task_id"], TaskStatus.FAILED)

    with pytest.raises(IncompatibleCheckpoint):
        agent.resume_task(task["task_id"], "tenant-a")


# 验证未收到确定回执时重试沿用原命令键。
def test_crm_unknown_result_is_retried_with_same_idempotency_key(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    command = {
        "item_id": item["item_id"],
        "tenant_id": "tenant-a",
        "reviewer_id": "user-1",
        "decision": "approved",
        "comment": None,
        "expected_version": 0,
        "idempotency_key": "approve-unknown",
        "crm_action": "create_or_update",
    }
    agent.repository.submit_review(**command)

    # 模拟远端已经写入但第一次响应超时的情况。
    class TimeoutOnceCrm(FakeCrmAdapter):
        # 准备只触发一次的超时开关。
        def __init__(self):
            super().__init__()
            # 标记是否为首次写入请求。
            self.first = True

        # 首次写入后模拟超时，再次调用时返回幂等回执。
        def upsert(self, *, idempotency_key: str, candidate: dict):
            record = super().upsert(idempotency_key=idempotency_key, candidate=candidate)
            if self.first:
                # 后续重试恢复正常响应。
                self.first = False
                raise CrmOutcomeUnknown("response lost after remote commit")
            return record

    # 为当前测试服务注入一次性超时适配器。
    agent.crm = TimeoutOnceCrm()
    first_attempt = agent.process_crm_commands(item["item_id"])
    unknown = agent.repository.get_crm_command(
        agent.repository.pending_crm_commands(item["item_id"])[0]["idempotency_key"]
    )
    assert first_attempt == 1
    assert unknown["status"] == "UNKNOWN"
    assert agent.get_task(task["task_id"], "tenant-a")["status"] == TaskStatus.WAITING_REVIEW

    assert agent.process_crm_commands(item["item_id"]) == 1
    updated = agent.list_review_items(task["task_id"], "tenant-a")[0]
    assert updated["opportunity_status"] == "SYNCED"
    assert len(agent.crm.records_by_key) == 1


# 验证新 Worker 接管过期命令后旧 Worker 无权覆盖结果。
def test_expired_crm_lease_is_reclaimed_and_stale_worker_is_fenced(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    agent.repository.submit_review(
        item_id=item["item_id"],
        tenant_id="tenant-a",
        reviewer_id="user-1",
        decision="approved",
        comment=None,
        expected_version=0,
        idempotency_key="crm-lease-approval",
        crm_action="create_or_update",
    )
    command_key = agent.repository.pending_crm_commands(item["item_id"])[0]["idempotency_key"]
    assert agent.repository.claim_crm_command(command_key, "worker-stale", lease_seconds=600)

    with agent.repository.connect() as db:
        db.execute(
            "UPDATE crm_commands SET lease_until = '2000-01-01T00:00:00+00:00' WHERE idempotency_key = ?",
            (command_key,),
        )
    assert agent.repository.pending_crm_commands(item["item_id"])[0]["idempotency_key"] == command_key
    assert agent.repository.claim_crm_command(command_key, "worker-current")

    with pytest.raises(LeaseLost):
        agent.repository.complete_crm_command(
            command_key, "worker-stale", "crm-stale", "late result"
        )
    agent.repository.complete_crm_command(command_key, "worker-current", "crm-current")

    command = agent.repository.get_crm_command(command_key)
    updated = agent.list_review_items(task["task_id"], "tenant-a")[0]
    assert command["status"] == "SUCCEEDED"
    assert command["crm_record_id"] == "crm-current"
    assert updated["opportunity_status"] == "SYNCED"


# 验证任务取消后不会重新派发结果未知的过期命令。
def test_cancelled_task_does_not_requeue_expired_unknown_crm_command(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    agent.repository.submit_review(
        item_id=item["item_id"],
        tenant_id="tenant-a",
        reviewer_id="user-1",
        decision="approved",
        comment=None,
        expected_version=0,
        idempotency_key="cancel-unknown-crm",
        crm_action="create_or_update",
    )
    command_key = agent.repository.pending_crm_commands(item["item_id"])[0]["idempotency_key"]
    assert agent.repository.claim_crm_command(command_key, "worker-crashed", lease_seconds=600)
    with agent.repository.connect() as db:
        db.execute(
            "UPDATE crm_commands SET lease_until = '2000-01-01T00:00:00+00:00' WHERE idempotency_key = ?",
            (command_key,),
        )

    assert agent.cancel_task(task["task_id"], "tenant-a")
    assert agent.repository.get_task(task["task_id"], "tenant-a")["status"] == TaskStatus.CANCELLED
    command = agent.repository.get_crm_command(command_key)
    assert command["status"] == "UNKNOWN"
    assert agent.repository.pending_crm_commands() == []
    assert agent.process_crm_commands() == 0


# 验证取消会标记尚未派发的 CRM 命令并停止重试。
def test_cancel_marks_undispatched_crm_command_and_stops_retry(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    agent.repository.submit_review(
        item_id=item["item_id"],
        tenant_id="tenant-a",
        reviewer_id="user-1",
        decision="approved",
        comment=None,
        expected_version=0,
        idempotency_key="cancel-before-crm",
        crm_action="create_or_update",
    )

    assert agent.cancel_task(task["task_id"], "tenant-a")
    assert agent.repository.pending_crm_commands(item["item_id"]) == []
    assert agent.process_crm_commands(item["item_id"]) == 0
    assert agent.get_task(task["task_id"], "tenant-a")["status"] == TaskStatus.CANCELLED


# 验证取消后不能再提交新的审核决定。
def test_cancel_rejects_new_review_decisions(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    assert agent.cancel_task(task["task_id"], "tenant-a")

    with pytest.raises(ReviewConflict):
        agent.repository.submit_review(
            item_id=item["item_id"],
            tenant_id="tenant-a",
            reviewer_id="user-1",
            decision="approved",
            comment=None,
            expected_version=0,
            idempotency_key="approve-after-cancel",
            crm_action="create_or_update",
        )
    assert agent.repository.pending_crm_commands() == []


# 验证在途写入返回后不会把已取消的任务改回完成状态。
def test_inflight_crm_write_finishes_but_task_remains_cancelled(agent, profile):
    task = agent.create_task("tenant-a", profile)
    item = agent.list_review_items(task["task_id"], "tenant-a")[0]
    agent.repository.submit_review(
        item_id=item["item_id"],
        tenant_id="tenant-a",
        reviewer_id="user-1",
        decision="approved",
        comment=None,
        expected_version=0,
        idempotency_key="approve-inflight",
        crm_action="create_or_update",
    )

    # 在远端操作执行期间触发取消，复现并发时序。
    class CancelDuringUpsertCrm(FakeCrmAdapter):
        # 在写入期间发起取消并返回模拟 CRM 回执。
        def upsert(self, *, idempotency_key: str, candidate: dict):
            agent.cancel_task(task["task_id"], "tenant-a")
            return super().upsert(idempotency_key=idempotency_key, candidate=candidate)

    # 注入能够在写入期间取消任务的适配器。
    agent.crm = CancelDuringUpsertCrm()
    assert agent.process_crm_commands(item["item_id"]) == 1

    updated = agent.list_review_items(task["task_id"], "tenant-a")[0]
    assert updated["opportunity_status"] == "SYNCED"
    assert updated["crm_record_id"]
    assert agent.get_task(task["task_id"], "tenant-a")["status"] == TaskStatus.CANCELLED


# 验证发现线索时取消任务会阻止生成审核项。
def test_cancel_during_discovery_prevents_review_item_persistence(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    repository.enqueue_task(
        task_id="cancel-during-discovery",
        tenant_id="tenant-a",
        profile=profile,
        idempotency_key="cancel-discovery-key",
    )
    job = repository.claim_next_task("worker-a")
    assert job["task_id"] == "cancel-during-discovery"
    assert repository.request_cancel("cancel-during-discovery", "tenant-a")
    assert repository.get_task("cancel-during-discovery", "tenant-a")["status"] == TaskStatus.CANCEL_REQUESTED

    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        graph = build_discovery_graph(repository, saver)
        graph.invoke(
            {
                "task_id": "cancel-during-discovery",
                "tenant_id": "tenant-a",
                "target_profile": profile,
            },
            config={"configurable": {"thread_id": "cancel-during-discovery"}},
        )

    assert repository.get_task("cancel-during-discovery", "tenant-a")["status"] == TaskStatus.CANCELLED
    assert repository.list_review_items("cancel-during-discovery", "tenant-a") == []


# 验证无效企业资料在写入审核列表前即被拦截。
def test_invalid_candidate_is_rejected_before_review_item_creation(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    repository.create_task("task-invalid", "tenant-a", profile)
    bad_candidate = {"company_name": "missing required fields"}
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        graph = build_discovery_graph(
            repository, saver, FixtureCandidateSource([bad_candidate])
        )
        with pytest.raises(ValidationError):
            graph.invoke(
                {
                    "task_id": "task-invalid",
                    "tenant_id": "tenant-a",
                    "target_profile": profile,
                },
                config={"configurable": {"thread_id": "task-invalid"}},
            )
    assert repository.list_review_items("task-invalid", "tenant-a") == []


# 验证空数据源可正常完成任务且无须人工审核。
def test_empty_source_finishes_task_without_review_items(tmp_path, profile):
    repository = AgentRepository(tmp_path / "agent.sqlite")
    repository.create_task("task-empty", "tenant-a", profile)
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
        graph = build_discovery_graph(repository, saver, FixtureCandidateSource([]))
        graph.invoke(
            {
                "task_id": "task-empty",
                "tenant_id": "tenant-a",
                "target_profile": profile,
            },
            config={"configurable": {"thread_id": "task-empty"}},
        )
    assert repository.get_task("task-empty", "tenant-a")["status"] == TaskStatus.COMPLETED
    assert repository.list_review_items("task-empty", "tenant-a") == []


# 验证队列作业完成后不会被重复消费。
def test_queued_task_is_processed_by_worker_once(agent, profile):
    task, created = agent.enqueue_task("tenant-a", profile, "queue-key")
    assert created is True
    assert task["status"] == TaskStatus.QUEUED
    assert agent.list_review_items(task["task_id"], "tenant-a") == []

    result = agent.run_next_task(worker_id="worker-a")
    job = agent.repository.get_task_job(task["task_id"])

    assert result["status"] == TaskStatus.WAITING_REVIEW
    assert job["status"] == "SUCCEEDED"
    assert agent.run_next_task(worker_id="worker-a") is None
    assert len(agent.list_review_items(task["task_id"], "tenant-a")) == 2


# 验证同一创建请求可重放，改变内容后不能沿用原键。
def test_task_creation_is_idempotent_and_rejects_key_reuse(agent, profile):
    first, created = agent.enqueue_task("tenant-a", profile, "same-task-key")
    second, second_created = agent.enqueue_task("tenant-a", profile, "same-task-key")

    assert created is True
    assert second_created is False
    assert second["task_id"] == first["task_id"]
    with pytest.raises(IdempotencyConflict):
        agent.enqueue_task(
            "tenant-a", {**profile, "regions": ["北京"]}, "same-task-key"
        )


# 验证 Worker 中断且租约到期后任务可被接管。
def test_task_queue_reclaims_expired_worker_lease(agent, profile):
    task, _ = agent.enqueue_task("tenant-a", profile, "lease-key")
    first_claim = agent.repository.claim_next_task("worker-crashed", lease_seconds=600)
    assert first_claim["task_id"] == task["task_id"]

    with agent.repository.connect() as db:
        db.execute(
            "UPDATE task_queue SET lease_until = '2000-01-01T00:00:00+00:00' WHERE task_id = ?",
            (task["task_id"],),
        )
    second_claim = agent.repository.claim_next_task("worker-restarted", lease_seconds=60)

    assert second_claim["task_id"] == task["task_id"]
    assert second_claim["attempts"] == 2
    assert agent.repository.finish_task_job(task["task_id"], "worker-crashed") is None


# 验证只有当前租约持有者才允许发送有效心跳。
def test_worker_lease_heartbeat_requires_current_owner(agent, profile):
    task, _ = agent.enqueue_task("tenant-a", profile, "heartbeat-key")
    claim = agent.repository.claim_next_task("worker-current")

    assert claim["task_id"] == task["task_id"]
    assert agent.repository.renew_task_lease(task["task_id"], "worker-current")
    assert not agent.repository.renew_task_lease(task["task_id"], "worker-stale")


# 验证暂时性错误触发重试，达到上限后转为最终失败。
def test_task_worker_retries_failures_then_marks_terminal_failure(agent, profile):
    task, _ = agent.enqueue_task("tenant-a", profile, "retry-key")
    claim = agent.repository.claim_next_task("worker-a")
    assert claim["attempts"] == 1
    assert agent.repository.fail_task_job(
        task["task_id"], "worker-a", "temporary", max_attempts=3, retry_delay_seconds=0
    ) == "QUEUED"
    claim = agent.repository.claim_next_task("worker-a")
    assert claim["attempts"] == 2
    assert agent.repository.fail_task_job(
        task["task_id"], "worker-a", "temporary", max_attempts=3, retry_delay_seconds=0
    ) == "QUEUED"
    claim = agent.repository.claim_next_task("worker-a")
    assert claim["attempts"] == 3
    assert agent.repository.fail_task_job(
        task["task_id"], "worker-a", "permanent", max_attempts=3
    ) == "FAILED"

    assert agent.get_task(task["task_id"], "tenant-a")["status"] == TaskStatus.FAILED
    assert agent.repository.get_task_job(task["task_id"])["status"] == "FAILED"
