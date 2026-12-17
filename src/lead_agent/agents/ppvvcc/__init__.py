from lead_agent.agents.ppvvcc.adapters.mock import MockAdapter as MockAdapter
from lead_agent.agents.ppvvcc.agent import Result as Result
from lead_agent.agents.ppvvcc.agent import WorkroomAgent as WorkroomAgent
from lead_agent.agents.ppvvcc.nodes.contacts import confirm as confirm
from lead_agent.agents.ppvvcc.nodes.contacts import recheck as recheck
from lead_agent.agents.ppvvcc.nodes.contacts import resolve_primary as resolve_primary
from lead_agent.agents.ppvvcc.nodes.contacts import role_review as role_review
from lead_agent.agents.ppvvcc.nodes.contacts import verify_primary as verify_primary
from lead_agent.agents.ppvvcc.nodes.evidence import collect as collect
from lead_agent.agents.ppvvcc.nodes.evidence import evidence_schema as evidence_schema
from lead_agent.agents.ppvvcc.nodes.evidence import finish as finish
from lead_agent.agents.ppvvcc.nodes.evidence import gap_close as gap_close
from lead_agent.agents.ppvvcc.nodes.evidence import task_confirm as task_confirm
from lead_agent.agents.ppvvcc.nodes.forms import ask as ask
from lead_agent.agents.ppvvcc.nodes.forms import choice as choice
from lead_agent.agents.ppvvcc.nodes.planning import current as current
from lead_agent.agents.ppvvcc.nodes.planning import dispatch as dispatch
from lead_agent.agents.ppvvcc.nodes.planning import edit_plan as edit_plan
from lead_agent.agents.ppvvcc.nodes.planning import feedback as feedback
from lead_agent.agents.ppvvcc.nodes.planning import select_gap as select_gap
from lead_agent.agents.ppvvcc.nodes.planning import update_plan as update_plan
from lead_agent.agents.ppvvcc.schemas import Case as Case
from lead_agent.agents.ppvvcc.schemas import Fact as Fact
from lead_agent.agents.ppvvcc.schemas import Plan as Plan

# 调试图显示文案，按起点、终点节点 ID 配置。
BRANCH_LABELS = {
    "confirm": {
        "finish": "未确认或无差距", "role_review": "复核角色",
        "select": "有开放差距", "verify_primary": "核实主攻",
    },
    "verify_primary": {"finish": "保留草稿", "identity": "已核实"},
    "role_review": {"confirm": "返回确认", "dual": "驳回建议", "recheck": "确认角色"},
    "select": {
        "evidence_form": "待补证", "feedback_form": "待反馈", "finish": "暂不推进",
        "gap_close": "待确认关闭", "plan_edit": "待定计划", "task_confirm": "待确认任务",
    },
    "plan_edit": {"dispatch": "确认下发", "plan_edit": "继续修订", "select": "重选差距"},
    "feedback_form": {
        "evidence_form": "取得成果", "feedback_form": "未完成或暂缓", "plan_edit": "修订计划",
    },
    "evidence_form": {"finish": "暂不复检", "gap_check": "差距复检", "task_check": "任务复检"},
    "task_confirm": {"evidence_form": "补充证据", "feedback_form": "重新反馈", "gap_check": "确认完成"},
    "gap_close": {"evidence_form": "补充证据", "finish": "本轮结束", "select": "仍有差距"},
}
