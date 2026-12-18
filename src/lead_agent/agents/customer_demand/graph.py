"""核心流程只定义一次，两种适配器共享。"""
from langgraph.graph import END, START, StateGraph

from . import rules
from .nodes import prepare, result
from .nodes.analyze import DemandNodes
from .state import DemandState


def build_graph(model, adapter):
    graph = StateGraph(DemandState)
    llm = DemandNodes(model)
    nodes = [
        ("validate_input", prepare.validate_input, "校验输入数据"),
        ("clean_messages", prepare.clean_messages, "整理聊天记录"),
        ("build_context", prepare.build_context, "构建分析上下文"),
        ("extract_demand", llm.extract_demand, "提取客户需求"),
        ("validate_analysis", rules.validate_analysis, "校验分析结果"),
        ("check_demand", rules.check_demand, "判断采购意向"),
        ("generate_advice", llm.generate_advice, "生成跟进建议"),
        ("ignore", result.ignore, "无有效需求"),
        *adapter.nodes(),
    ]
    for order, (key, func, title) in enumerate(nodes):
        graph.add_node(key, func, metadata={"title": title, "order": order})

    graph.add_edge(START, "validate_input")
    graph.add_edge("validate_input", "clean_messages")
    graph.add_edge("clean_messages", "build_context")
    graph.add_edge("build_context", "extract_demand")
    graph.add_edge("extract_demand", "validate_analysis")
    graph.add_edge("validate_analysis", "check_demand")
    graph.add_conditional_edges(
        "check_demand", lambda s: s["route"],
        {"advice": "generate_advice", "ignore": "ignore"},
    )
    graph.add_edge("ignore", "finish")
    adapter.connect(graph)
    graph.add_edge("finish", END)
    return graph
