from typing import TypedDict


# 图中共享的上下文，类似有字段约束的 Map。total=False 允许节点逐步补齐键，运行时仍是字典。
class LeadAgentState(TypedDict, total=False):
    # 条件节点将本次判定写入状态，供路由与历史回放读取。
    branch_decision: dict
    # 业务任务 ID，同时作为 LangGraph 的 thread_id 定位检查点。
    task_id: str
    # 当前任务所属租户，用于隔离业务数据。
    tenant_id: str
    # 已序列化的画像，供搜索与匹配节点读取。
    target_profile: dict
    # 搜索阶段写入原始候选，抽取阶段用整理后的列表覆盖同一个键。
    candidates: list[dict]
    # 通过筛选的企业及其匹配理由。
    matched_candidates: list[dict]
    # 在匹配结果上附加总分和等级，作为持久化节点的输入。
    scored_candidates: list[dict]
    # 本轮生成的审核项主键，暂停时交给审核环节。
    review_item_ids: list[str]
    # 人工节点已放行的标志，CRM 同步进度仍由仓储单独维护。
    review_complete: bool
    # 图中的阶段状态，查询最新业务进度时以任务表为准。
    status: str
    # 检查点中保存的状态结构版本，供重启恢复时核验。
    schema_version: int
    # 预留的流程错误列表，具体任务异常由服务层记录。
    errors: list[str]
