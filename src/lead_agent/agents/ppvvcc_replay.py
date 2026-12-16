"""直接用正式请求调试核心图。不会连接生产服务，也不加载本地角色、周期或云客台账。"""

from pydantic import model_validator

from lead_agent import (
    cos_scale,
    cos_workroom,
    inference,
    review_dates,
    role_profiles,
    workroom_cycles,
    workroom_graph,
    workroom_memory,
    workroom_review,
    workroom_rules,
    workroom_verification,
)
from lead_agent.agent_registry import BaseAgent, register_agent
from lead_agent.cos_workroom import DTO


class ReplayRequest(inference.RunRequest):
    """工作台只回放一份自足的快照，不可引用正式运行或授权回执。"""

    @model_validator(mode="after")
    def single_snapshot(self):
        if self.confirmed_history or self.wait_for_evidence:
            raise ValueError(
                "单次回放不读取正式历史，请移除 confirmed_history 并关闭 wait_for_evidence"
            )
        return self


class ReplayResult(DTO):
    result: dict


def example(operation):
    op = "10000000-0000-4000-8000-000000000001"
    contact = "20000000-0000-4000-8000-000000000001"
    review = None
    if operation != "ppvvcc":
        review = dict(
            id="T-1" if operation == "task_review" else "G-1",
            revision=1,
            target="确认会面" if operation == "task_review" else "确认试点",
            criteria="本人书面确认会面时间"
            if operation == "task_review"
            else "本人书面确认试点范围和验收日期",
            required_contact_id=contact,
        )
    return dict(
        tenant_id="demo-tenant",
        subject_id="sales-A",
        operation=operation,
        snapshot_id="SNAP-001",
        snapshot_version=1,
        as_of="2025-12-16T10:00:00+08:00",
        review=review,
        input=dict(
            opportunity=dict(
                id=op,
                name="老场温控改造",
                customer_name="模拟客户",
                stage_key="recommend_solution",
                stage_version=2,
                project_type="long",
            ),
            primary_contact=dict(name="陈工", id=contact, verified=True),
            evidence=[
                dict(
                    id="30000000-0000-4000-8000-000000000001",
                    opportunity_id=op,
                    source="wechat",
                    medium="text",
                    version=1,
                    author_contact_id=contact,
                    speaker="陈工",
                    role="supporter",
                    quote="我愿意帮你引荐周总。我确认12月17日上午9点与你见面，试点条件另议。",
                    occurred_at="2025-12-16T09:00:00+08:00",
                )
            ],
        ),
    )


@register_agent(
    code="ppvvcc_replay",
    name="PPVVCC · 正式快照调试",
    category="商机攻坚",
    version=1,
    description="粘贴单次 /runs 请求，对照正式节点、Prompt 与提案。可切换六维、任务复检和 GAP 复检样例。仅写调试记录。",
    input_schema=ReplayRequest,
    output_schema=ReplayResult,
    sample=example("ppvvcc"),
)
class ReplayAgent(BaseAgent):
    uses_model = True
    requires_model = True
    examples = [example(op) for op in ("ppvvcc", "task_review", "gap_review")]
    revision_modules = (
        review_dates,
        inference,
        workroom_graph,
        workroom_review,
        role_profiles,
        cos_workroom,
        workroom_rules,
        workroom_cycles,
        workroom_memory,
        workroom_verification,
        cos_scale,
    )

    graph_source = staticmethod(workroom_graph.build_graph)

    def build_graph(self):
        return workroom_graph.build_graph(
            self.model, inference.ProductionAdapter(self.model)
        )
