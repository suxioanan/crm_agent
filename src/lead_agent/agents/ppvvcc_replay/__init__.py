from .agent import ReplayAgent as ReplayAgent
from .examples import example as example
from .schemas import ReplayRequest as ReplayRequest
from .schemas import ReplayResult as ReplayResult

# 调试图显示文案，按起点、终点节点 ID 配置。
BRANCH_LABELS = {
    "compare": {"extract_events": "六维分析", "timeline": "证据复检"},
    "trust": {"infer_roles": "六维分析", "task_check": "任务复检", "gap_check": "GAP复检"},
}
