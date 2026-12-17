"""纯 Python 示例，演示动态字段、条件分支和类型化人工中断，金额为模拟数据。"""

from typing import TypedDict


class State(TypedDict, total=False):
    customer: str
    level: str
    lines: list[dict]
    total: int
    outcome: str
    advice: str
