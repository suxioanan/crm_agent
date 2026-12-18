"""客户需求分析。注册由工作台扫描 agent.py 完成。"""

# 调试图显示文案，按起点、终点节点 ID 配置。
BRANCH_LABELS = {
    "check_demand": {"generate_advice": "有需求", "ignore": "无需求"},
    "human_review": {"finish": "确认", "reject": "驳回"},
}
