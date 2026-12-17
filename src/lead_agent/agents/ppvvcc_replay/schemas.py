"""直接用正式请求调试核心图。不会连接生产服务，也不加载本地角色、周期或云客台账。"""

from pydantic import model_validator

from lead_agent.agents.ppvvcc.adapters import production as inference
from lead_agent.agents.ppvvcc.schemas import DTO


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
