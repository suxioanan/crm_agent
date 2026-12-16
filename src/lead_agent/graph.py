from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from time import perf_counter

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from lead_agent.llm import ModelCallLimitExceeded, ModelProvider
from lead_agent.models import (
    ExtractedCandidateFacts,
    LeadAgentState,
    LeadCandidate,
    MatchResult,
    ScoreResult,
    TargetProfile,
    TaskStatus,
)
from lead_agent.observability import log_event
from lead_agent.providers import CandidateSource, FixtureCandidateSource
from lead_agent.repository import AgentRepository, TaskCancelled
from lead_agent.runs import capture_model
from lead_agent.tools import create_candidate_search_tool
from lead_agent.workflows import Flow, initial

# 写入检查点的状态结构版本，恢复时服务层会核对兼容性。
SCHEMA_VERSION = 2


# 工作台预览与实际抽取使用同一份提示词，避免调试页面与执行结果不一致。
def extraction_prompts(
    source_candidate: LeadCandidate, flow: Flow | None = None
) -> tuple[str, str]:
    flow = flow or initial()
    return flow.system, flow.user.replace(
        "{source}", source_candidate.model_dump_json()
    )


# 可拖入的节点采用白名单实现，只接受结构化参数。
def rule_function(spec, active):
    def rule(state):
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        if spec.kind == "quality":
            return {
                "candidates": [
                    c
                    for c in state["candidates"]
                    if c["confidence"] * 100 >= spec.value
                ]
            }
        scores = state.get("scored_candidates", [])
        if spec.kind == "filter":
            return {
                "scored_candidates": [
                    s for s in scores if s["score"]["score"] >= spec.value
                ]
            }
        if spec.kind == "limit":
            ranked = sorted(scores, key=lambda s: s["score"]["score"], reverse=True)
            return {"scored_candidates": ranked[: spec.value]}
        if spec.metric == "best_score":
            value = max((s["score"]["score"] for s in scores), default=0)
        else:
            value = len(
                state.get(
                    "scored_candidates",
                    state.get("matched_candidates", state["candidates"]),
                )
            )
        return {
            "branch_decision": {
                "node": spec.id,
                "value": value,
                "threshold": spec.value,
                "port": "yes" if value >= spec.value else "no",
            }
        }

    rule.__name__ = spec.id
    rule.workflow_spec = spec
    return rule


# 工作流工厂。内部节点通过闭包共享仓储、数据源和模型，返回编译后的图供 Service 调用。
def build_discovery_graph(
    repository: AgentRepository,
    checkpointer: BaseCheckpointSaver | None,
    candidate_source: CandidateSource | None = None,
    interrupt_before: list[str] | None = None,
    model_provider: ModelProvider | None = None,
    max_model_calls_per_task: int = 50,
    *,
    prepare_task: Callable[[LeadAgentState], dict] | None = None,
    input_schema: type = LeadAgentState,
    analysis_only: bool = False,
    observe: Callable | None = None,
    workflow: Flow | None = None,
):
    workflow = workflow or initial()
    outgoing = workflow.validate_graph()
    if workflow.model_policy == "offline":
        model_provider = None
    source = candidate_source or FixtureCandidateSource()
    candidate_search = create_candidate_search_tool(source)

    # 节点开始前检查任务是否仍可执行。取消时写回状态并返回 False，超时异常交由上层处理。
    def active(state: LeadAgentState) -> bool:
        if analysis_only:
            return True
        try:
            repository.check_task_active(state["task_id"], state["tenant_id"])
            return True
        except TaskCancelled:
            repository.set_task_status(state["task_id"], TaskStatus.CANCELLED)
            return False

    # 返回条件路由函数，类似 Java 的 Function<State, String>。已取消走 END，否则进入指定节点。
    def after(next_node: str):
        return lambda state: (
            END if state.get("status") == TaskStatus.CANCELLED else next_node
        )

    # 第 1 步，校验目标画像，返回可序列化字段与版本号。LangGraph 将返回的字段合并到共享状态。
    def validate_input(state: LeadAgentState) -> dict:
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        profile = TargetProfile.model_validate(state["target_profile"])
        return {
            "target_profile": profile.model_dump(mode="json"),
            "schema_version": SCHEMA_VERSION,
        }

    # 第 2 步，有指定域名时只补查该企业，否则通过 LangChain 工具搜索最多 50 家企业。
    def search(state: LeadAgentState) -> dict:
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        profile = TargetProfile.model_validate(state["target_profile"])
        if profile.target_company_domain:
            if not hasattr(source, "enrich"):
                raise RuntimeError(
                    "candidate source does not support targeted enrichment"
                )
            candidates = source.enrich(
                profile,
                profile.target_company_domain,
                profile.requested_fields,
            )
            return {"candidates": candidates}
        return {
            "candidates": candidate_search.invoke(
                {
                    "target_profile": profile.model_dump(mode="json"),
                    "max_results": workflow.max_results,
                }
            )
        }

    # 第 3 步，按域名合并证据。启用模型后优先复用已抽取事实，并保留原始来源供人工核验。
    def extract(state: LeadAgentState) -> dict:
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        candidates = []
        # 相当于以域名为键的 LinkedHashMap。先合并证据，后续每家企业只遍历一次。
        source_candidates: dict[str, dict] = {}
        for raw_candidate in state.get("candidates", []):
            normalized = LeadCandidate.model_validate(raw_candidate).model_dump(
                mode="json"
            )
            key = normalized["domain"]
            if key not in source_candidates:
                source_candidates[key] = normalized
                continue
            existing = source_candidates[key]
            evidence_keys = {
                (item["source_url"], item["observed_at"])
                for item in existing["evidence"]
            }
            for evidence in normalized["evidence"]:
                evidence_key = (evidence["source_url"], evidence["observed_at"])
                if evidence_key not in evidence_keys:
                    existing["evidence"].append(evidence)
                    evidence_keys.add(evidence_key)
        for raw_candidate in source_candidates.values():
            if not active(state):
                return {"status": TaskStatus.CANCELLED}
            source_candidate = LeadCandidate.model_validate(raw_candidate)
            candidate = source_candidate.model_dump(mode="json")
            if model_provider is not None:
                source_hash = hashlib.sha256(
                    json.dumps(candidate, sort_keys=True).encode()
                ).hexdigest()
                cached = repository.get_extraction_result(
                    state["task_id"], source_candidate.dedup_key, source_hash
                )
                call_started = perf_counter()
                system_prompt, user_prompt = extraction_prompts(
                    source_candidate, workflow
                )
                # 缓存命中时直接校验已有事实，只有走 else 分支才消耗本任务的调用额度。
                if cached is not None:
                    facts = ExtractedCandidateFacts.model_validate(cached)
                else:
                    if not repository.start_model_call(
                        state["task_id"], max_model_calls_per_task
                    ):
                        raise ModelCallLimitExceeded(
                            f"task exceeded {max_model_calls_per_task} model calls"
                        )
                    try:
                        exchange = None
                        with_usage = getattr(
                            model_provider, "generate_structured_with_usage", None
                        )
                        if callable(with_usage):
                            generation = with_usage(
                                system_prompt=system_prompt,
                                user_prompt=user_prompt,
                                response_model=ExtractedCandidateFacts,
                            )
                            facts = ExtractedCandidateFacts.model_validate(
                                generation.output
                            )
                            exchange = getattr(generation, "exchange", None)
                            usage = generation.usage
                            input_tokens = usage.input_tokens
                            output_tokens = usage.output_tokens
                            duration_ms = usage.duration_ms
                        else:
                            facts = ExtractedCandidateFacts.model_validate(
                                model_provider.generate_structured(
                                    system_prompt=system_prompt,
                                    user_prompt=user_prompt,
                                    response_model=ExtractedCandidateFacts,
                                )
                            )
                            input_tokens = output_tokens = None
                            duration_ms = round(
                                (perf_counter() - call_started) * 1000, 2
                            )
                    except Exception as exc:
                        failed_usage = getattr(exc, "usage", None)
                        failed_in = getattr(failed_usage, "input_tokens", None)
                        failed_out = getattr(failed_usage, "output_tokens", None)
                        capture_model(
                            model_provider.model_name,
                            system_prompt,
                            user_prompt,
                            source_candidate.model_dump_json(),
                            round((perf_counter() - call_started) * 1000, 2),
                            inputs=failed_in,
                            outputs=failed_out,
                            exchange=getattr(exc, "exchange", None),
                        )
                        repository.finish_model_call(
                            state["task_id"],
                            input_tokens=failed_in,
                            output_tokens=failed_out,
                            duration_ms=round(
                                (perf_counter() - call_started) * 1000, 2
                            ),
                            failed=True,
                        )
                        raise
                    capture_model(
                        model_provider.model_name,
                        system_prompt,
                        user_prompt,
                        source_candidate.model_dump_json(),
                        duration_ms,
                        facts,
                        input_tokens,
                        output_tokens,
                        exchange=exchange,
                    )
                    repository.finish_model_call(
                        state["task_id"],
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        duration_ms=duration_ms,
                    )
                    repository.save_extraction_result(
                        state["task_id"],
                        source_candidate.dedup_key,
                        source_hash,
                        facts.model_dump(mode="json"),
                    )
                    log_event(
                        logging.getLogger("lead_agent.model"),
                        "model.structured_call.completed",
                        task_id=state["task_id"],
                        provider=model_provider.provider_name,
                        model=model_provider.model_name,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        duration_ms=duration_ms,
                    )
                # 模型只负责抽取事实，下面三项身份和来源字段始终以原始记录为准。
                candidate.update(facts.model_dump(mode="json"))
                candidate["domain"] = source_candidate.dedup_key
                candidate["website"] = str(source_candidate.website)
                candidate["evidence"] = [
                    evidence.model_dump(mode="json")
                    for evidence in source_candidate.evidence
                ]
            candidates.append(
                LeadCandidate.model_validate(candidate).model_dump(mode="json")
            )
        return {"candidates": candidates}

    # 第 4 步，排除行业优先，再要求命中目标行业。指定地区时还需匹配所在地。
    def match_profile(state: LeadAgentState) -> dict:
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        profile = TargetProfile.model_validate(state["target_profile"])
        matched = []
        for candidate in state.get("candidates", []):
            candidate_industries = {value.casefold() for value in candidate["industry"]}
            excluded = {value.casefold() for value in profile.excluded_industries}
            wanted = {value.casefold() for value in profile.industry}
            if candidate_industries & excluded or not candidate_industries & wanted:
                continue
            if profile.regions and candidate.get("location") not in profile.regions:
                continue
            reasons = ["行业符合 ICP"]
            if candidate.get("location"):
                reasons.append(f"地区：{candidate['location']}")
            matched.append(
                {
                    "candidate": candidate,
                    "match": MatchResult(matched=True, reasons=reasons).model_dump(),
                }
            )
        return {"matched_candidates": matched}

    # 第 5 步，用画像、业务信号、置信度、证据四项规则算百分制分数并分级，无需调用模型。
    def score(state: LeadAgentState) -> dict:
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        scored = []
        for item in state.get("matched_candidates", []):
            candidate = item["candidate"]
            signal_score = 30 if candidate.get("business_signals") else 0
            confidence_score = round(candidate["confidence"] * 25)
            evidence_score = min(15, len(candidate.get("evidence", [])) * 15)
            profile_score = 30
            total = min(
                100, profile_score + signal_score + confidence_score + evidence_score
            )
            grade = (
                "A"
                if total >= 85
                else "B"
                if total >= 70
                else "C"
                if total >= 50
                else "D"
            )
            result = ScoreResult(
                score=total,
                grade=grade,
                reasons=[
                    "画像匹配：30/30",
                    f"业务信号：{signal_score}/30",
                    f"数据可信度：{confidence_score + evidence_score}/40",
                ],
                risk_flags=[] if candidate.get("evidence") else ["missing_evidence"],
            )
            scored.append(
                {
                    "candidate": candidate,
                    "match": item["match"],
                    "score": result.model_dump(),
                }
            )
        return {"scored_candidates": scored}

    # 第 6 步，保存候选快照并返回审核项 ID。有记录就等待审核，空结果直接完成。
    def persist_review_items(state: LeadAgentState) -> dict:
        if analysis_only:
            return {"review_item_ids": []}
        if not active(state):
            return {"status": TaskStatus.CANCELLED}
        task = repository.get_task(state["task_id"], state["tenant_id"])
        if task is None:
            raise KeyError("task not found")
        item_ids = repository.persist_review_items(
            task_id=state["task_id"],
            tenant_id=state["tenant_id"],
            scored_candidates=state.get("scored_candidates", []),
        )
        return {
            "review_item_ids": item_ids,
            "status": TaskStatus.WAITING_REVIEW if item_ids else TaskStatus.COMPLETED,
        }

    # 第 7 步，有审核项时通过 interrupt 暂停。恢复后检查服务层传回的完成标记。
    def human_review(state: LeadAgentState) -> dict:
        item_ids = state.get("review_item_ids", [])
        if not item_ids:
            return {"review_complete": True}
        # 首次执行在这里暂停，恢复时节点会从头执行，interrupt 返回 Command 携带的恢复值。
        result = interrupt(
            {
                "task_id": state["task_id"],
                "review_item_ids": item_ids,
                "reason": "human_decisions_required",
            }
        )
        if not isinstance(result, dict) or result.get("review_complete") is not True:
            raise ValueError("human review resumed without a completed review result")
        return {"review_complete": True}

    # 下面只注册节点与跳转关系。真正执行发生在 AgentService 调用 graph.invoke 时。
    builder = StateGraph(LeadAgentState, input_schema=input_schema)
    handlers = {
        fn.__name__: fn
        for fn in (
            validate_input,
            search,
            extract,
            match_profile,
            score,
            persist_review_items,
            human_review,
        )
    }
    for spec in workflow.nodes:
        node = handlers.get(spec.id) or rule_function(spec, active)
        builder.add_node(spec.id, observe(node) if observe else node)
    if prepare_task is not None:
        builder.add_node("prepare_sample", prepare_task)
        builder.add_edge(START, "prepare_sample")
        builder.add_edge("prepare_sample", "validate_input")
    else:
        builder.add_edge(START, "validate_input")

    def choose(state):
        if state.get("status") == TaskStatus.CANCELLED:
            return "cancel"
        return state["branch_decision"]["port"]

    for current, ports in outgoing.items():
        if analysis_only and current == "persist_review_items":
            builder.add_edge(current, END)
            continue
        if current == "human_review":
            builder.add_edge(current, END)
        elif "next" in ports:
            following = ports["next"]
            builder.add_conditional_edges(current, after(following), [following, END])
        else:
            builder.add_conditional_edges(current, choose, {**ports, "cancel": END})
    return builder.compile(
        checkpointer=checkpointer,
        interrupt_before=interrupt_before or [],
    )
