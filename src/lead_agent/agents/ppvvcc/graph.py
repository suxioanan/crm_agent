"""PPVVCC V2 共享图的节点注册、执行顺序和分支。"""

from langgraph.graph import StateGraph

from lead_agent.agents.ppvvcc import role_profiles, rules
from lead_agent.agents.ppvvcc.nodes import cycles, memory, verification
from lead_agent.agents.ppvvcc.nodes.core import Core, compare
from lead_agent.agents.ppvvcc.nodes.core import review_window as review_window
from lead_agent.agents.ppvvcc.state import State


def build_graph(model, adapter):
    """唯一定义核心图。适配器只装配输入、输出和本地人工交互边。"""
    core = Core(model, adapter)
    graph = StateGraph(State)
    nodes = [
        ("identity", memory.resolve, "映射商机联系人"),
        ("profile_reuse", role_profiles.reuse, "复用角色档案"),
        ("coverage", rules.coverage, "覆盖与角色核查"),
        ("compare", compare, "识别新增与更正"),
        ("extract_events", core.extract_events, "提取原文事实"),
        ("timeline", rules.timeline, "时间线与冲突"),
        ("trust", verification.trust, "证据可信度分级"),
        ("infer_roles", verification.infer_roles, "业务角色推断"),
        ("score", rules.score, "按量表定档"),
        ("inherit", cycles.inherit, "复核上轮评分"),
        ("assess", core.assess, "阻碍与行动建议"),
        ("validate", rules.review_draft, "核验分数与引用"),
        ("reconcile", cycles.reconcile, "关联历史差距"),
        ("revalidate", core.revalidate, "增量复检计划与差距"),
        ("dual", verification.dual, "已核实与待核实分"),
    ]
    checks = [
        ("task_check", core.task_check, "任务复检"),
        ("gap_check", core.gap_check, "GAP 复检"),
    ]
    for order, (key, fn, title) in enumerate(adapter.nodes(nodes, checks)):
        graph.add_node(key, fn, metadata={"title": title, "order": order})
    for left, right in zip(nodes, nodes[1:]):
        if left[0] == "compare" and adapter.standalone:
            graph.add_conditional_edges(
                "compare",
                lambda s: (
                    "extract_events" if s["operation"] == "ppvvcc" else "timeline"
                ),
                ["extract_events", "timeline"],
            )
        elif left[0] == "trust" and adapter.standalone:
            routes = {
                "ppvvcc": "infer_roles",
                "task_review": "task_check",
                "gap_review": "gap_check",
            }
            graph.add_conditional_edges("trust", lambda s: s["operation"], routes)
        else:
            graph.add_edge(left[0], right[0])
    adapter.connect(graph)
    return graph
