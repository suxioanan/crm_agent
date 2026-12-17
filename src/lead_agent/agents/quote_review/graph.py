"""纯 Python 示例，演示动态字段、条件分支和类型化人工中断，金额为模拟数据。"""

from langgraph.graph import END, START, StateGraph

from .nodes import review, route, standard
from .state import State


def build_graph(summarize):
    graph = StateGraph(State)
    graph.add_node("calculate", summarize, metadata={"title": "汇总报价"})
    graph.add_node("review", review, metadata={"title": "人工复核"})
    graph.add_node("standard", standard, metadata={"title": "常规报价"})
    graph.add_edge(START, "calculate")
    graph.add_conditional_edges(
        "calculate", route, {"人工复核": "review", "常规报价": "standard"}
    )
    graph.add_edge("standard", END)
    graph.add_edge("review", END)
    return graph
