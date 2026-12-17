"""复用正式快照图，不引入本地模拟业务节点。"""

from lead_agent.agents.ppvvcc.adapters.production import ProductionAdapter
from lead_agent.agents.ppvvcc.graph import build_graph as build_shared_graph


def build_graph(model):
    return build_shared_graph(model, ProductionAdapter(model))
