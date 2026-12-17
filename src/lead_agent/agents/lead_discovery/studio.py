"""Studio 只运行内置企业样本，绝不读取生产连接串，也不向真实模型发送数据。"""

from pathlib import Path
from uuid import uuid4

from typing_extensions import TypedDict

from lead_agent.agents.lead_discovery.graph import build_discovery_graph
from lead_agent.agents.lead_discovery.schemas import (
    LeadAgentState,
    TargetProfile,
    TaskStatus,
)
from lead_agent.repository import AgentRepository


# 只暴露画像输入，避免用户在调试器中传入已有业务任务的 ID。
class SampleInput(TypedDict, total=False):
    # 可直接提交空对象体验默认示例，也可修改行业和地区观察过滤结果。
    target_profile: dict


# 由本地调试服务器接管线程及检查点，业务库放在单独的调试目录。
def build_studio_graph(path: Path):
    repository = AgentRepository(path)

    # 每次开始新一轮调试都创建独立任务，恢复 interrupt 时不会重新进入此节点。
    def prepare_sample(state: LeadAgentState) -> dict:
        profile = TargetProfile.model_validate(
            state.get(
                "target_profile",
                {
                    "industry": ["制造业", "物流"],
                    "regions": ["上海", "江苏"],
                },
            )
        ).model_dump(mode="json")
        task_id = str(uuid4())
        repository.create_task(task_id, "studio", profile)
        repository.set_task_status(task_id, TaskStatus.RUNNING)
        return {
            "task_id": task_id,
            "tenant_id": "studio",
            "target_profile": profile,
            "status": TaskStatus.RUNNING,
            "review_complete": False,
            "candidates": [],
            "matched_candidates": [],
            "scored_candidates": [],
            "review_item_ids": [],
            "errors": [],
        }

    return build_discovery_graph(
        repository,
        None,
        prepare_task=prepare_sample,
        input_schema=SampleInput,
    )
