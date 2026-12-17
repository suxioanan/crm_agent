"""直接用正式请求调试核心图。不会连接生产服务，也不加载本地角色、周期或云客台账。"""

from lead_agent.agent_registry import BaseAgent, register_agent
from lead_agent.agents.ppvvcc import graph as shared_graph
from lead_agent.agents.ppvvcc.adapters import production
from lead_agent.agents.ppvvcc.agent import CORE_MODULES

from . import examples as samples
from . import graph, schemas
from .examples import example
from .schemas import ReplayRequest, ReplayResult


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
    revision_modules = (graph, schemas, samples, production, *CORE_MODULES)

    graph_source = staticmethod(shared_graph.build_graph)

    def build_graph(self):
        return graph.build_graph(self.model)
