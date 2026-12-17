"""纯 Python 示例，演示动态字段、条件分支和类型化人工中断，金额为模拟数据。"""

import json

from lead_agent.agent_registry import BaseAgent, register_agent

from . import graph, nodes, prompts, schemas, state
from .schemas import Quote, Result
from .state import State


@register_agent(
    code="quote_review",
    version=2,
    name="报价复核 Agent",
    category="销售报价",
    description="汇总多条产品报价，按客户等级和金额分流。重点客户或万元以上订单进入人工复核。启用模型时生成复核建议。",
    input_schema=Quote,
    output_schema=Result,
    sample={
        "customer": "示例养殖场",
        "level": "重点",
        "lines": [{"product": "温控器", "quantity": 2, "price": 3600}],
    },
)
class QuoteAgent(BaseAgent):
    uses_model = True

    revision_modules = (graph, schemas, nodes, state, prompts)
    graph_source = staticmethod(graph.build_graph)

    def summarize(self, state: State):
        """本地计算合计金额，启用模型后由 LangChain 生成复核建议，不改变金额或审批条件。"""
        result = nodes.calculate(state)
        if self.model is not None:
            advice = self.model.generate_structured(
                system_prompt=prompts.SYSTEM,
                user_prompt=json.dumps(
                    dict(
                        level=state["level"],
                        lines=state["lines"],
                        total=result["total"],
                    ),
                    ensure_ascii=False,
                ),
                response_model=schemas.Advice,
            )
            result["advice"] = advice.advice
        return result

    def build_graph(self):
        return graph.build_graph(self.summarize)
