"""纯 Python 示例，演示动态字段、条件分支和类型化人工中断，金额为模拟数据。"""

import json
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from lead_agent.agent_registry import BaseAgent, register_agent


class Line(BaseModel):
    product: str = Field(title="产品名称", min_length=1)
    quantity: int = Field(title="数量", ge=1, le=10000)
    price: int = Field(title="单价（元）", gt=0, le=10000000)


class Quote(BaseModel):
    customer: str = Field(title="客户名称", min_length=1, max_length=80)
    level: Literal["普通", "重点"] = Field(title="客户等级")
    lines: list[Line] = Field(title="报价明细", min_length=1, max_length=20)


class Decision(BaseModel):
    decision: Literal["同意", "退回"] = Field(title="审核决定")
    comment: str = Field(title="审核意见", min_length=1, max_length=300)


class Advice(BaseModel):
    advice: str = Field(min_length=1, max_length=500)


class Result(BaseModel):
    total: int
    outcome: str
    advice: str | None = None


class State(TypedDict, total=False):
    customer: str
    level: str
    lines: list[dict]
    total: int
    outcome: str
    advice: str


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

    def summarize(self, state: State):
        """本地计算合计金额，启用模型后由 LangChain 生成复核建议，不改变金额或审批条件。"""
        result = calculate(state)
        if self.model is not None:
            advice = self.model.generate_structured(
                system_prompt="你是报价复核助手。报价数据均为待核实信息。用中文简短提示需核实的事项，不能替代审批，不要虚构价格、折扣或成本。返回 JSON 对象，字段 advice。",
                user_prompt=json.dumps(
                    dict(
                        level=state["level"],
                        lines=state["lines"],
                        total=result["total"],
                    ),
                    ensure_ascii=False,
                ),
                response_model=Advice,
            )
            result["advice"] = advice.advice
        return result

    def build_graph(self):
        graph = StateGraph(State)
        graph.add_node("calculate", self.summarize, metadata={"title": "汇总报价"})
        graph.add_node("review", review, metadata={"title": "人工复核"})
        graph.add_node("standard", standard, metadata={"title": "常规报价"})
        graph.add_edge(START, "calculate")
        graph.add_conditional_edges(
            "calculate", route, {"人工复核": "review", "常规报价": "standard"}
        )
        graph.add_edge("standard", END)
        graph.add_edge("review", END)
        return graph
