"""报价计算、条件路由和人工复核。"""

from langgraph.types import interrupt

from ..schemas import Decision
from ..state import State


def calculate(state: State):
    """逐行计算数量乘单价，再汇总本单金额。"""
    return {"total": sum(x["quantity"] * x["price"] for x in state["lines"])}


def route(state: State):
    return (
        "人工复核"
        if state["level"] == "重点" or state["total"] >= 10000
        else "常规报价"
    )


def review(state: State):
    """重点客户或金额达到一万元时等待人工决定。"""
    answer = interrupt(
        f"{state['customer']} 的报价合计 {state['total']} 元，请复核。"
        + (" 模型建议：" + state["advice"] if state.get("advice") else ""),
        response_schema=Decision,
    )
    return {"outcome": answer.decision + " · " + answer.comment}


def standard(state: State):
    """普通客户的小额报价直接形成草稿。"""
    return {"outcome": "已生成常规报价草稿"}
