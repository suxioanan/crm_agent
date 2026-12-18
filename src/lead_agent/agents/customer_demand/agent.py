"""注册入口。启动时只构图，模型请求放在运行节点里。"""
from lead_agent.agent_registry import BaseAgent, register_agent

from . import examples, graph, prompts, rules, schemas, state
from .adapters import mock
from .nodes import analyze, prepare, result, review


@register_agent(
    code="customer_demand",
    name="客户需求分析 Agent",
    category="商机分析",
    description="从沟通记录提取采购意向，核对证据并交给销售审核。",
    version=1,
    input_schema=schemas.DemandInput,
    output_schema=schemas.DemandOutput,
    sample=examples.sample(),
)
class CustomerDemandAgent(BaseAgent):
    uses_model = True
    requires_model = True
    revision_modules = (
        graph, state, schemas, examples, prompts, rules,
        prepare, analyze, review, result, mock,
    )
    graph_source = staticmethod(graph.build_graph)

    def build_graph(self):
        return graph.build_graph(self.model, mock.MockAdapter())
