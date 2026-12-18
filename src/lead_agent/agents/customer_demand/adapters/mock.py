"""本地工作台负责审核交互。"""
from ..nodes import review, result


class MockAdapter:
    def nodes(self):
        return [
            ("human_review", review.human_review, "人工确认需求"),
            ("finish", result.finish, "输出分析结果"),
            ("reject", result.reject, "标记驳回"),
        ]

    def connect(self, graph):
        graph.add_edge("generate_advice", "human_review")
        graph.add_conditional_edges(
            "human_review", lambda s: s["decision"],
            {"确认": "finish", "驳回": "reject"},
        )
        graph.add_edge("reject", "finish")
