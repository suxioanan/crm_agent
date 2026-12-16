from __future__ import annotations

from typing import Literal, TypedDict
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator


# 统一 HTTP 地址的主机和默认端口，去掉片段标识，拒绝缺少主机或含账号密码的地址。
def normalize_url(value: str) -> str:
    parsed = urlsplit(str(value).strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("source URL must be an absolute HTTP URL")
    host = parsed.hostname.lower()
    if parsed.username or parsed.password:
        raise ValueError("source URL must not contain credentials")
    port = parsed.port
    if port and (parsed.scheme.lower(), port) not in {("http", 80), ("https", 443)}:
        host = f"{host}:{port}"
    return urlunsplit((parsed.scheme.lower(), host, parsed.path or "/", parsed.query, ""))


# 去掉域名前缀 www. 和末尾点并转小写，拒绝混入路径、端口等内容的值。
def normalize_domain(value: str) -> str:
    domain = str(value).strip().lower().rstrip(".").removeprefix("www.")
    if not domain or "/" in domain or ":" in domain or " " in domain:
        raise ValueError("domain must be a hostname")
    return domain


# 目标客户画像 DTO。BaseModel 提供字段校验，default_factory 为每个实例创建独立列表。
class TargetProfile(BaseModel):
    # 至少指定一个目标行业，候选企业命中其中一项即可。
    industry: list[str] = Field(min_length=1)
    # 可接受的地区列表，空列表代表不限地区。
    regions: list[str] = Field(default_factory=list)
    # 排除行业，命中时即使同时满足目标行业也会被过滤。
    excluded_industries: list[str] = Field(default_factory=list)
    # 画像声明的必需字段，当前匹配节点只按行业和地区筛选。
    required_fields: list[str] = Field(
        default_factory=lambda: ["company_name", "source_url"]
    )
    # 补查企业的域名，存在时工作流改走定向 enrich 查询。
    target_company_domain: str | None = None
    # 补查对象名称，便于识别本次跟进的企业。
    target_company_name: str | None = None
    # 审核人希望补充的资料字段，作为参数交给数据源。
    requested_fields: list[str] = Field(default_factory=list)


# 一条可追溯的来源证据，随企业候选一同保存。
class Evidence(BaseModel):
    # 证据原文链接，同采集时间一起用于合并重复证据。
    source_url: HttpUrl
    # 来源页面或材料的标题。
    title: str
    # 支撑企业信息或业务信号的原文摘要。
    summary: str
    # 观察到该证据的时间字符串，同一链接不同时间的记录可并存。
    observed_at: str

    # 类方法类似 Java 静态工厂中的预处理，在 Pydantic 转成 HttpUrl 前规范化链接。
    @field_validator("source_url", mode="before")
    @classmethod
    def canonical_url(cls, value: str) -> str:
        return normalize_url(value)


# 进入筛选流程的企业候选 DTO，包含企业身份、业务信号与来源。
class LeadCandidate(BaseModel):
    # 面向审核人展示的企业名称。
    company_name: str = Field(min_length=1)
    # 标准化名称，用于统一企业名称的表达，当前去重依据为域名。
    normalized_name: str = Field(min_length=1)
    # 企业官网，校验时须与企业域名一致。
    website: HttpUrl
    # 规范化后的企业域名，决定哪些候选归入同一家企业。
    domain: str = Field(min_length=1)
    # 企业所属行业标签，用于和目标画像求交集。
    industry: list[str] = Field(default_factory=list)
    # 企业所在地，画像限定地区时参与匹配。
    location: str | None = None
    # 资料中可识别的业务动向，有信号时计入评分。
    business_signals: list[str] = Field(default_factory=list)
    # 至少提供一条来源，供销售复核抽取结果。
    evidence: list[Evidence] = Field(min_length=1)
    # 资料可信度，取值 0 到 1，评分时折算为最多 25 分。
    confidence: float = Field(ge=0, le=1)

    # 在字段类型转换前统一企业官网格式。
    @field_validator("website", mode="before")
    @classmethod
    def canonical_website(cls, value: str) -> str:
        return normalize_url(value)

    # 在非空校验前清理域名，避免大小写或 www. 导致重复。
    @field_validator("domain", mode="before")
    @classmethod
    def canonical_domain(cls, value: str) -> str:
        return normalize_domain(value)

    # 在整个对象构建后检查官网与域名是否一致，并检查业务信号是否有来源。
    @model_validator(mode="after")
    def require_signal_evidence(self) -> "LeadCandidate":
        if self.website.host.removeprefix("www.") != self.domain:
            raise ValueError("candidate domain must match website host")
        if self.business_signals and not self.evidence:
            raise ValueError("business signals must include source evidence")
        return self

    # 只读计算属性，类似 getDedupKey()，调用处直接用 candidate.dedup_key 取值。
    @property
    def dedup_key(self) -> str:
        return self.domain


# 模型可返回的事实字段白名单。官网、域名和原始证据由程序从来源记录回填。
class ExtractedCandidateFacts(BaseModel):
    # 从输入材料中提取的企业名称。
    company_name: str = Field(min_length=1)
    # 模型整理后的标准名称。
    normalized_name: str = Field(min_length=1)
    # 根据来源资料识别出的行业列表。
    industry: list[str] = Field(default_factory=list)
    # 从材料中识别的所在地，可缺省。
    location: str | None = None
    # 模型从资料中提炼的业务动向。
    business_signals: list[str] = Field(default_factory=list)
    # 模型对本次抽取结果的置信度，超出 0 到 1 会校验失败。
    confidence: float = Field(ge=0, le=1)


# 画像匹配结果，和候选资料一起传入评分节点。
class MatchResult(BaseModel):
    # 是否满足目标画像，当前流程只向下游传递匹配项。
    matched: bool
    # 记录命中哪些条件，便于审核人理解入选原因。
    reasons: list[str]
    # 预留的缺失字段清单，默认空列表。
    missing_fields: list[str] = Field(default_factory=list)


# 规则评分结果，保存总分、等级和评分依据。
class ScoreResult(BaseModel):
    # 各项规则累计的总分，范围为 0 到 100。
    score: int = Field(ge=0, le=100)
    # 根据总分划分的 A 至 D 级。
    grade: Literal["A", "B", "C", "D"]
    # 各项得分说明，方便审核人核算总分。
    reasons: list[str]
    # 候选数据的风险标志，例如缺少证据。
    risk_flags: list[str] = Field(default_factory=list)


# 任务状态常量集合，类似 Java 的 static final String，值会写入任务表。
class TaskStatus:
    # 已创建任务，尚未开始执行。
    CREATED = "CREATED"
    # 已入队，等待 Worker 首次领取或重试。
    QUEUED = "QUEUED"
    # 工作流正在执行。
    RUNNING = "RUNNING"
    # 仍有待审核、补资料、合并或待处理的 CRM 命令。
    WAITING_REVIEW = "WAITING_REVIEW"
    # 本轮处理结束，无候选也可直接完成。
    COMPLETED = "COMPLETED"
    # 审核已处理，但存在失败的 CRM 写入。
    PARTIAL_COMPLETED = "PARTIAL_COMPLETED"
    # 任务执行失败，错误原因由任务记录保存。
    FAILED = "FAILED"
    # 已收到取消请求，等待正在处理的操作结束。
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    # 取消已生效，停止后续处理。
    CANCELLED = "CANCELLED"


# 审核接口接受的动作常量，决定事务中创建的后续记录。
class ReviewDecision:
    # 通过审核，生成待同步的 CRM 命令。
    APPROVED = "approved"
    # 拒绝本条候选。
    REJECTED = "rejected"
    # 按当前企业和所缺字段创建补查任务。
    NEED_MORE_DATA = "need_more_data"
    # 发起合并申请，等待二次审批。
    MERGE_DUPLICATE = "merge_duplicate"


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
