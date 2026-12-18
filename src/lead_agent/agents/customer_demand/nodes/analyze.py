"""仅这两个业务节点调用大模型。"""
import json

from .. import prompts
from ..schemas import DemandAnalysis, FollowUpAdvice
from ..state import DemandState


class DemandNodes:
    def __init__(self, model):
        # 工作台预览图时允许为 None。运行时由 Worker 注入。
        self.model = model

    def extract_demand(self, state: DemandState):
        """第一轮，提取采购事实和证据编号。"""
        result = self.model.generate_structured(
            system_prompt=prompts.EXTRACT,
            user_prompt=state["context"],
            response_model=DemandAnalysis,
        )
        return {"analysis": result.model_dump(mode="json")}

    def generate_advice(self, state: DemandState):
        """第二轮，只对有证据的有效需求生成跟进建议。"""
        result = self.model.generate_structured(
            system_prompt=prompts.ADVICE,
            user_prompt=json.dumps(state["analysis"], ensure_ascii=False),
            response_model=FollowUpAdvice,
        )
        return {"advice": result.advice}
