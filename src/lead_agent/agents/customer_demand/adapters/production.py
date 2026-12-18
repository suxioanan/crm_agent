"""预留给 Go 的图内适配器。只返回提案，当前示例没有挂载正式 HTTP 路由。"""
from ..nodes import result


def proposal(state):
    return {"status": "PENDING_CONFIRM", "comment": "等待业务系统确认"}


class ProductionAdapter:
    def nodes(self):
        return [
            ("proposal", proposal, "生成待确认提案"),
            ("finish", result.finish, "输出分析结果"),
        ]

    def connect(self, graph):
        graph.add_edge("generate_advice", "proposal")
        graph.add_edge("proposal", "finish")
