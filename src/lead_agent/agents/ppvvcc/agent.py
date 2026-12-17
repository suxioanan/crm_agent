"""COS V2 商机作战室。确认、下发、任务验收与 GAP 关闭分别中断，所有写入限于本地调试线程。"""

import json
from pathlib import Path

from lead_agent import review_dates
from lead_agent.agent_registry import BaseAgent, register_agent
from lead_agent.agents.ppvvcc import (
    graph,
    prompts,
    role_profiles,
    rules,
    scale,
    schemas,
    state,
)
from lead_agent.agents.ppvvcc.adapters import mock
from lead_agent.agents.ppvvcc.adapters.mock import MockAdapter
from lead_agent.agents.ppvvcc.nodes import (
    contacts,
    core,
    cycles,
    evidence,
    forms,
    memory,
    planning,
    verification,
)
from lead_agent.agents.ppvvcc.nodes import review as workroom_review
from lead_agent.agents.ppvvcc.schemas import (
    SCALES,
    Case,
    Fact,
    Plan,
    Result,
    check_scope,
    facts,
)

# 快照调试和本地作战室共同依赖的版本范围。
CORE_MODULES = (
    state,
    core,
    scale,
    prompts,
    review_dates,
    cycles,
    graph,
    workroom_review,
    rules,
    memory,
    schemas,
    verification,
    role_profiles,
)


@register_agent(
    code="ppvvcc",
    name="PPVVCC Agent",
    version=2,
    category="商机攻坚",
    description="本地业务模拟 · 共享正式推理核心，另含联系人复核、跨周期追踪、人工确认和模拟派单。",
    input_schema=Case,
    output_schema=Result,
)
class WorkroomAgent(BaseAgent):
    uses_model = True
    requires_model = True
    revision_modules = (mock, forms, contacts, planning, evidence, *CORE_MODULES)
    prepare_context = staticmethod(memory.prepare)

    @staticmethod
    def validate_reply(node, answer, state):
        # 在恢复前拒绝错误表单，保留原检查点供销售更正。
        if (node, answer.get("action")) in (
            ("verify_primary", "保留草稿"),
            ("evidence_form", "保留开放项并结束调试"),
        ):
            return
        if node == "verify_primary":
            if (
                not int(answer["contact"].replace("-", ""), 16)
                or len(answer["basis"].strip()) < 5
                or not answer["name"].strip()
                or rules.has(answer["name"], "未核实|占位|待确认|未知|未指定")
            ):
                raise ValueError("请补充真实联系人和核实依据")
            if any(
                r["id"] == answer["contact"] and r["name"] != answer["name"].strip()
                for r in state["contact_review"]["candidates"]
            ):
                raise ValueError("所填姓名与候选人编号不一致")
        if node == "role_review" and answer["outcome"] != "返回草稿":
            from uuid import UUID

            if answer.get("reason", "").strip() in ("", "-"):
                raise ValueError("请说明核实或驳回依据")
            if answer["outcome"] != "驳回建议":
                p = next(
                    x
                    for x in state["verification"]["roles"]
                    if x["key"] == answer["key"]
                )
                if not p["role"] or (
                    answer["outcome"] == "确认权力支持者"
                    and p["role"] != "power_supporter"
                ):
                    raise ValueError(
                        "无对应角色证据，不能升级。请补充核实材料后重新分析"
                    )
                cid = answer.get("contact", "")
                if not rules.has(cid, r"^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$"):
                    raise ValueError("请填写已核实的联系人 UUID，不允许凭称呼推断。")
                if (
                    str(UUID(cid)) != cid
                    or UUID(cid).int == 0
                    or (p["contact_id"] and cid != p["contact_id"])
                ):
                    raise ValueError("需填写与原映射一致的非空联系人 UUID")
                if any(
                    r.get("author_contact_id") == cid
                    and r["role"]
                    not in (
                        "unknown",
                        (
                            "supporter"
                            if answer["outcome"] == "确认支持者"
                            else "power_supporter"
                        ),
                    )
                    for r in state["context"]["evidence"]
                ):
                    raise ValueError("与已有项目角色冲突，请核对原始映射")
        if (
            node == "feedback_form"
            and answer["choice"] in ("未完成", "暂缓")
            and not answer.get("note", "").strip()
        ):
            raise ValueError("未完成或暂缓时请说明原因")
        if node == "evidence_form":
            rows = facts(answer["evidence"], state["context"]["opportunity"]["id"])
            baseline = {e["id"]: e for e in state["context"]["evidence"]}
            previous = {
                r["id"]: r for r in state.get("feedback", {}).get("evidence", [])
            }
            for row in rows:
                old = previous.get(row["id"])
                if old and any(
                    old.get(k) != row.get(k)
                    for k in Fact.model_fields
                    if k not in {"summary", "revision", "active", "can_correct"}
                ):
                    raise ValueError("不能改写已提交的证据，请移除旧记录并另加新活动。")
                check_scope(Fact.model_validate(row), state["context"]["opportunity"])
                if row["id"] in baseline and baseline[row["id"]] != row:
                    raise ValueError("原分析活动已更正，请重新核实分析快照")
        if node == "plan_edit":
            Plan.model_validate(
                {k: answer[k] for k in Plan.model_fields if k in answer}
            )

    examples = json.loads(
        Path(__file__).with_name("pp_examples.json").read_text(encoding="utf8")
    )
    rubric = SCALES

    graph_source = staticmethod(graph.build_graph)

    def build_graph(self):
        return graph.build_graph(self.model, MockAdapter())
