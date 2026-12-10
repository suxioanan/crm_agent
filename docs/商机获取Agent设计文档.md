# 商机获取 Agent 设计文档

> 文档版本：v1.0  
> 编制日期：2026-12-03  
> 目标：基于 LangGraph + LangChain 构建一个可持续获取、筛选、审核并入库的商机 Agent。  
> 当前阶段：设计阶段，本文档用于后续 PoC 和开发实施。

## 1. 背景与目标

### 1.1 背景

商机获取不是一次性的问答，而是一个包含外部数据获取、信息抽取、客户画像匹配、评分、人工审核和 CRM 入库的长流程任务。流程中存在以下特点：

- 数据源数量不固定，可能包括搜索引擎、企业公开官网、行业目录、招聘信息、新闻和授权 API。
- 外部请求可能超时、限流或返回不完整内容，需要重试、降级和断点恢复。
- LLM 适合做信息理解和抽取，但不适合单独承担去重、权限、写库和金额等确定性逻辑。
- 商机结果需要保留来源、证据和评分原因，便于销售人员复核。
- 写入 CRM 属于有副作用的操作，必须支持人工确认、幂等和审计。

### 1.2 目标

第一期实现以下闭环：

```text
输入客户画像
  -> 搜索候选公司
  -> 抽取公司与商机信号
  -> 匹配客户画像
  -> 评分和排序
  -> 人工审核
  -> 写入 CRM
```

系统应满足：

1. 一个任务可以暂停、恢复、重试和查看执行轨迹。
2. 每个商机都能追溯到来源 URL、抓取时间和原始证据摘要。
3. LLM 输出必须经过结构化校验，不合格结果不能直接进入 CRM。
4. CRM 写入具有幂等能力，重复执行不会产生重复商机。
5. 关键步骤支持人工审核，默认不自动触达联系人。
6. 通过配置即可替换模型、搜索工具、CRM 和评分规则。

### 1.3 非目标

第一期暂不实现：

- 自动批量发送邮件、短信、私信或添加联系人。
- 绕过登录、验证码、付费墙或网站访问限制。
- 直接把所有来源网页内容长期存入知识库。
- 多 Agent 自主协商架构。
- 自动决定销售策略或承诺报价。

## 2. 总体架构

### 2.1 技术选型

| 层次 | 组件 | 职责 |
|---|---|---|
| 流程编排 | LangGraph | 管理状态、节点、条件分支、循环、暂停和恢复 |
| LLM 与工具 | LangChain | 模型调用、提示词、工具封装、结构化输出 |
| Agent 服务 | Python + FastAPI | 提供任务创建、查询、审核和恢复接口 |
| 状态持久化 | LangGraph Checkpointer + Redis/PostgreSQL | 保存任务状态、断点和执行记录 |
| 业务数据 | PostgreSQL 或现有业务数据库 | 保存商机、来源、评分和审核记录 |
| 异步执行 | Celery/RQ 或现有消息队列 | 执行长任务、定时任务和重试任务 |
| 业务系统 | 现有 Spring Boot | 提供用户、租户、CRM 和权限能力 |
| 外部系统 | 搜索服务、企业数据 API、CRM | 提供候选数据和最终业务落库 |

首期建议采用以下默认边界，接入前根据现有基础设施确认队列和数据库：

- Spring Boot 是前端唯一业务入口，负责登录态、用户权限、租户上下文和 CRM 业务写入；浏览器不直接持有 Agent 内部接口凭证。
- Python Agent 负责任务编排、模型调用、数据源适配和候选结果生成，不直接访问 CRM 业务表，也不自行信任请求体中的 `tenant_id` 或 `reviewer_id`。
- Spring Boot 通过服务间认证调用 Agent。服务间请求传递经验证的用户/租户上下文；Agent 对租户和权限仍做资源归属校验，不能把内部网络可达当成授权。
- CRM Adapter 放在 Agent 侧时，只调用 Spring Boot 明确提供的内部 CRM API；CRM 字段映射、业务权限和最终写库仍由 Spring Boot 控制。若现有 CRM 适配能力已在 Java 侧，则由 Spring Boot 执行 upsert，Agent 只提交经过审核的写入命令。
- Agent 任务和候选数据使用独立的 Agent 数据库或独立 schema。除非现有平台已有统一任务基础设施，不与 CRM 表共享写入职责。

### 2.2 推荐部署方式

LangGraph 运行时建议作为独立的 Python Agent 服务部署，不直接嵌入现有 Java 服务：

```text
┌──────────────────────┐
│ 管理端 / CRM 前端      │
└──────────┬───────────┘
           │ HTTP / SSE
┌──────────▼───────────┐
│ Spring Boot 业务系统   │  用户、租户、权限、CRM API
└──────────┬───────────┘
           │ 内部 API
┌──────────▼───────────┐
│ lead-agent Python 服务 │  FastAPI + LangGraph + LangChain
└──────┬─────────┬─────┘
       │         │
       │         ├── Redis / PostgreSQL：状态、任务、结果
       │         └── 消息队列：异步任务、重试、定时执行
       │
       ├── 搜索服务 / 企业数据 API / 网页抓取服务
       └── CRM Adapter：CRM、飞书、企业微信等
```

Spring Boot 和 Agent 服务之间通过内部 API 通信。对前端的任务、审核和进度 API 由 Spring Boot 提供或代理；Agent 内部 API 仅供受认证的服务间调用。Agent 服务不直接绕过业务系统访问用户权限、租户和 CRM 表；需要写入业务系统时，使用明确的内部接口。

### 2.2.1 首期异步执行拓扑

长任务通过队列交给独立 Worker 执行，HTTP 请求只负责校验、创建任务并返回 `task_id`，不等待搜索和模型处理完成：

```text
前端 -> Spring Boot API -> Agent API -> PostgreSQL（创建任务/幂等键）
                                      -> 消息队列 -> Agent Worker
                                                    -> LangGraph
                                                    -> 搜索/模型服务
                                                    -> PostgreSQL（候选/证据/审核项）
Agent Worker -> Spring Boot 内部 CRM API（审核通过后写入）
```

首期优先复用现有消息队列和运维设施；若没有可复用队列，则在 PoC 阶段选定一种任务队列实现，不同时引入 Celery、RQ 和其他 MQ。定时调度可以由现有调度平台触发创建任务，第一期不要求 Worker 自带调度器。需要明确队列投递至少一次时的消费幂等、可见性超时/租约、死信或失败任务处理，以及 Worker 横向扩展和并发限制。

本项目当前 PoC 使用 SQLite 队列表验证入队、幂等、租约续期/过期重领和失败重试；这是本地开发适配器，不代表生产队列选型。生产环境接入前需将任务队列替换为已确认的消息基础设施，并验证事务 outbox、重复投递、积压和死信处理。

### 2.3 组件分工

```text
LangGraph
├── search_node          搜索候选公司
├── extract_node         抽取结构化信息
├── match_node           匹配客户画像
├── score_node           商机评分
├── persist_review_items 保存待审核项
└── human_review         interrupt 等待所有审核项决策后恢复

LangChain
├── ChatModel            调用大语言模型
├── StructuredOutput     输出 LeadCandidate 等结构化对象
├── SearchTool           调用搜索或数据源
└── ExtractTool          网页正文和字段提取

审核 API / CRM Worker
├── 记录逐项审核决策
├── 生成幂等 CRM 写入命令
└── 通过 Spring Boot 内部 API 执行 CRM upsert

普通代码 / 业务服务
├── schema 校验
├── 去重
├── 规则评分
├── 权限校验
├── 幂等控制
├── 审计日志
└── 数据合规处理
```

## 3. 核心业务流程

### 3.1 主流程

```text
CREATED
  -> QUEUED
  -> RUNNING (搜索、抽取、匹配、评分)
  -> WAITING_REVIEW (候选与审核项已持久化，发现执行结束)

审核项独立流转：
PENDING -> APPROVED -> SYNC_PENDING -> SYNCED
        ├── REJECTED
        ├── NEED_MORE_DATA -> 定向补充任务
        └── MERGE_PENDING -> 人工确认合并目标
```

任务级错误按重试策略重新入队；超过重试上限进入 `FAILED` 或 `PARTIAL_COMPLETED`，并保留失败原因和最后状态。单条 CRM 同步失败只更新对应商机/审核项状态，不应让整批发现任务回滚。

### 3.2 输入：客户画像 ICP

第一期客户画像建议采用结构化输入，不让用户只输入一段自然语言：

```json
{
  "industry": ["制造业", "物流"],
  "regions": ["上海", "江苏"],
  "company_size": {
    "employee_min": 50,
    "employee_max": 2000
  },
  "revenue_range": {
    "currency": "CNY",
    "min": null,
    "max": null
  },
  "signals": [
    "近期招聘供应链负责人",
    "正在建设数字化系统",
    "近期完成融资"
  ],
  "excluded_industries": ["博彩", "高风险金融"],
  "required_fields": ["company_name", "website", "source_url"]
}
```

自然语言描述可以由 LLM 转换成该结构，但转换结果必须展示给用户确认后再执行任务。

### 3.3 搜索节点

职责：根据 ICP 生成查询条件，调用搜索或授权数据源，产出候选来源。

输入：

- `target_profile`
- `search_cursor`
- `source_config`

输出：

- 候选 URL
- 来源类型
- 搜索关键词
- 来源时间
- 原始标题和摘要

约束：

- 搜索节点只负责发现候选，不直接判断最终商机。
- 每个任务限制最大查询数、最大候选数和最大外部请求数。
- 对相同 URL 规范化后去重。
- 记录来源和查询词，保证结果可追溯。

### 3.4 信息抽取节点

职责：从候选网页或 API 响应中抽取公司基础信息、业务信号和证据。

建议输出：

```json
{
  "company_name": "示例科技有限公司",
  "normalized_name": "示例科技",
  "website": "https://example.com",
  "industry": ["物流软件"],
  "location": "上海",
  "employee_count": null,
  "funding_status": null,
  "business_signals": [
    {
      "type": "招聘",
      "description": "招聘供应链系统产品负责人",
      "evidence": "网页原文摘要",
      "source_url": "https://example.com/jobs/1",
      "observed_at": "2026-12-03T00:00:00Z"
    }
  ],
  "contacts": [],
  "confidence": 0.82,
  "missing_fields": ["employee_count"]
}
```

联系人字段第一期默认只保存公开、合法且必要的信息；不从不明来源批量收集个人敏感信息。

### 3.5 客户画像匹配节点

匹配采用“规则优先，LLM 辅助”的方式：

1. 代码规则判断地区、行业、员工数、排除项等确定性条件。
2. LLM 判断网页语义是否与业务信号匹配。
3. 输出 `matched`、`not_matched` 或 `need_more_data`。
4. 记录每个判断维度和证据，禁止只保存一个总分。

建议结果：

```json
{
  "match_status": "matched",
  "dimensions": {
    "industry": {"matched": true, "reason": "..."},
    "region": {"matched": true, "reason": "..."},
    "company_size": {"matched": null, "reason": "缺少公开数据"},
    "business_signal": {"matched": true, "reason": "..."}
  },
  "missing_data": ["employee_count"],
  "confidence": 0.78
}
```

### 3.6 商机评分节点

评分由确定性规则和 LLM 解释组成。最终分数由代码计算，避免模型随意改变权重。

第一期建议评分维度：

| 维度 | 权重 | 说明 |
|---|---:|---|
| 客户画像匹配度 | 30 | 行业、地区、规模、排除项 |
| 业务需求信号 | 30 | 招聘、采购、项目、融资、扩张等 |
| 时效性 | 15 | 信号发生距今时间 |
| 数据可信度 | 15 | 来源质量、字段完整度、证据强度 |
| 可触达性 | 10 | 企业官网、公开业务邮箱等合法渠道 |

评分结果至少包含：

- `score`：0-100 的整数。
- `grade`：`A`、`B`、`C`、`D`。
- `reasons`：逐维度原因。
- `risk_flags`：来源不可信、信息过期、疑似重复等风险。
- `recommended_action`：人工研究、进入 CRM、暂缓或丢弃。

### 3.7 人工审核节点

人工审核是第一期的必选节点，不允许默认自动写入所有结果。

审核页面需要展示：

- 公司名称、官网、行业和地区。
- 商机信号、信号时间和来源 URL。
- 匹配维度、评分明细和模型置信度。
- 原文证据摘要。
- 已有 CRM 匹配结果。
- 审核动作：通过、拒绝、补充信息、合并重复记录。

审核结果：

```json
{
  "decision": "approved",
  "reviewer_id": "user-001",
  "reviewed_at": "2026-12-03T08:00:00+08:00",
  "comment": "官网和招聘信号均有效",
  "crm_action": "create_or_update"
}
```

审核列表和逐条决策仍由业务 API 读写数据库，每次决策以审核项为粒度记录版本和事件。当前 PoC 在审核项持久化后让任务 Graph 进入 `human_review` interrupt，并以任务 `task_id` 作为 `thread_id`；审核 API 记录每条决定，当该任务所有审核项都有决定后通过 `Command(resume=...)` 恢复 Graph。这样 Graph 的审核节点有明确的暂停/恢复语义，同时逐条审核状态仍以业务数据库为准。需要补充信息或合并的审核决定也算完成本轮人工审核，但其业务状态可继续保持待处理。

通过的审核项产生 CRM 写入命令，由独立 Worker 异步执行，不在可重放的 Graph 节点直接调用 CRM。需要补充信息时创建定向补充任务/Graph 执行，不重跑整批候选。PoC 覆盖暂停、逐条决策、全部决定后恢复、重复提交和 CRM 命令幂等。

当前 PoC 的补充信息审核要求明确提供 `requested_fields`，并依据原商机域名创建新的定向任务；该任务走 `CandidateSource.enrich`，不重新执行全量搜索。重复商机审核必须指定同租户目标商机，生成带版本号的合并请求；另一个审核者可显式确认或拒绝。确认只更新 Agent 本地合并关系，真实 CRM 合并行为留待 CRM Adapter 契约和服务能力确定后接入。

模型调用预算由 `LEAD_AGENT_MODEL_MAX_CALLS_PER_TASK` 配置并在每次调用前原子预留。用量记录包含调用数、失败数、输入/输出 Token、累计耗时和未知用量次数；预算耗尽会终止任务且不进行队列重试。离线抽取评测通过显式注入 `ModelProvider` 运行，指标和逐样本结果可保存为 JSON；普通测试使用 mock Provider，不会请求外部模型。

### 3.8 CRM 入库适配层

CRM 入库必须通过 Adapter 层，屏蔽不同 CRM 的字段差异：

```python
class CrmAdapter(Protocol):
    def find_existing(self, lead: LeadCandidate) -> ExistingRecord | None: ...
    def create_lead(self, lead: LeadCandidate) -> CrmRecord: ...
    def update_lead(self, record_id: str, lead: LeadCandidate) -> CrmRecord: ...
```

写入策略：

1. 使用 `normalized_name + normalized_domain` 查找已有企业。
2. 找到唯一记录时更新来源、信号和评分，不重复创建。
3. 存在多个疑似匹配时进入人工合并，不自动写入。
4. 每次写入携带 `idempotency_key`。
5. CRM 写入成功后保存外部记录 ID 和响应摘要。

## 4. LangGraph 状态设计

### 4.1 状态对象

建议第一期使用 TypedDict 或 Pydantic 状态模型：

```python
class LeadAgentState(TypedDict, total=False):
    task_id: str
    thread_id: str
    tenant_id: str
    target_profile: TargetProfile
    query_plan: list[SearchQuery]
    search_results: list[SearchResult]
    candidates: list[LeadCandidate]
    qualified_leads: list[QualifiedLead]
    review_items: list[ReviewItem]
    review_item_ids: list[str]
    cursor: dict
    retry_count: dict[str, int]
    warnings: list[str]
    errors: list[AgentError]
    status: str
    schema_version: int
```

### 4.2 节点和边

```text
START
  -> validate_input
  -> build_query_plan
  -> search (分页/限额循环)
  -> extract candidates
  -> deduplicate
  -> match_profile
  -> score
  -> persist_opportunities_and_review_items
  -> finish_discovery (task = WAITING_REVIEW)

审核 API -> persist_item_decision
  ├── approved -> enqueue_crm_upsert -> CRM Adapter -> persist_sync_result
  ├── rejected -> close_review_item
  ├── need_more_data -> enqueue_targeted_enrichment
  └── merge_duplicate -> persist_merge_target -> enqueue_crm_upsert
END
```

候选处理应定义批次大小和并发上限；搜索结果分页继续直到候选上限、查询上限或预算耗尽。无结果时任务正常完成并记录原因。每个审核项可独立进入 CRM 同步，因此任务状态和单条商机/审核项状态不能共用一个状态字段。

节点设计原则：

- 节点输入输出明确，避免节点之间依赖隐式全局变量。
- 节点内的外部调用必须有超时和重试上限。
- 节点应尽量幂等，允许从 checkpoint 重放。
- 外部副作用集中在有幂等保护的 Worker/Adapter，不在 LLM 或发现 Graph 节点中直接写 CRM。
- 规则和模型判断分离，便于测试和替换模型。

### 4.3 任务状态与审核项状态

任务、商机和审核项是不同生命周期对象，分别维护状态：

| 对象 | 状态示例 | 含义 |
|---|---|---|
| 任务 | `CREATED`、`QUEUED`、`RUNNING`、`WAITING_REVIEW`、`PARTIAL_COMPLETED`、`COMPLETED`、`FAILED`、`CANCEL_REQUESTED`、`CANCELLED` | 一次发现/补充执行的总体进度；无候选时可正常完成，部分结果或同步失败按策略进入部分完成 |
| 商机 | `NEW`、`PENDING_REVIEW`、`APPROVED`、`REJECTED`、`SYNC_PENDING`、`SYNCED`、`SYNC_FAILED`、`MERGED` | CRM 候选业务记录的当前状态 |
| 审核项 | `PENDING`、`APPROVED`、`REJECTED`、`NEED_MORE_DATA`、`MERGE_PENDING`、`CLOSED` | 单条待审核记录；每次决策带审核项版本，避免并发覆盖 |

上表是建议枚举，实施前应根据现有 CRM 和任务平台统一命名，并补齐每种状态的合法前驱/后继、触发者和终态。Graph 执行完成不代表业务任务已完成：任务在候选持久化后进入 `WAITING_REVIEW`，待所有审核项进入终态且 CRM 同步命令成功或明确失败后，任务才进入 `COMPLETED` 或 `PARTIAL_COMPLETED`。无候选任务可直接完成；待审核项长期未处理时保持 `WAITING_REVIEW`，由超时策略告警或取消，不自动批准。

取消采用协作式语义：`CANCEL_REQUESTED` 后 Worker 在安全边界停止后续搜索/模型调用，并禁止尚未发出的 CRM 命令；已开始的 CRM 请求无法保证撤销，必须记录其最终结果。CRM 写入命令应有唯一业务幂等键和可查询结果，避免取消与网络重试造成重复创建。

```text
CREATED -> QUEUED -> RUNNING -> WAITING_REVIEW -> COMPLETED
                          ├── PARTIAL_COMPLETED
                          ├── FAILED
                          └── CANCEL_REQUESTED -> CANCELLED
```

状态转换必须记录操作者/触发源、时间、原因、对象版本和关联 `trace_id`。审核决策接口使用乐观锁（例如 `expected_version`）和幂等键；相同决策重放返回原结果，过期版本返回冲突，不覆盖已处理决策。

## 5. 数据模型

### 5.1 任务表与商机主表

建议增加任务表 `lead_agent_task`，作为任务状态、请求参数快照、执行预算和最终统计的业务事实来源。至少记录 `task_id`、`tenant_id`、创建者、ICP/来源配置版本、任务状态、取消标记、预算、代码/Graph 状态版本、开始/结束时间和失败摘要。不要把完整业务结果只存在 LangGraph checkpoint 中。

#### 5.1.1 商机主表

建议表名：`lead_agent_opportunity`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | bigint/uuid | 主键 |
| `tenant_id` | bigint/string | 租户标识 |
| `task_id` | string | 来源任务 |
| `company_name` | varchar | 公司名称 |
| `normalized_name` | varchar | 标准化名称 |
| `domain` | varchar | 企业域名 |
| `industry` | json | 行业信息 |
| `location` | varchar | 地区 |
| `score` | int | 0-100 |
| `grade` | varchar | A/B/C/D |
| `match_status` | varchar | 匹配结果 |
| `crm_record_id` | varchar | 外部 CRM 记录 ID |
| `status` | varchar | 待审核、已通过、已拒绝、已入库等 |
| `dedup_key` | varchar | 去重键 |
| `created_at` | timestamp | 创建时间 |
| `updated_at` | timestamp | 更新时间 |

建议唯一索引：`tenant_id + dedup_key`。若商机可能跨任务重复发现，应明确商机主记录与 `task_id` 的关系（例如独立任务关联表），避免用单个 `task_id` 覆盖历史发现来源。

### 5.2 来源证据表

建议表名：`lead_agent_evidence`。

保存：

- 商机 ID。
- 来源 URL 和来源类型。
- 搜索关键词。
- 页面标题和证据摘要。
- 抓取时间和信号发生时间。
- 内容哈希。
- 抽取模型和提示词版本。
- 可信度。

原始网页内容如需保存，应设置保留期限和访问权限；默认只保存必要摘要。

### 5.3 审核记录表

建议表名：`lead_agent_review`。

保存每次审核动作，不覆盖历史记录：

- `opportunity_id`
- `reviewer_id`
- `decision`
- `comment`
- `before_snapshot`
- `after_snapshot`
- `created_at`

审核项应有独立当前状态、版本号和对应商机/任务 ID；审核历史表只追加，不以覆盖当前状态代替审计。并发审核时基于版本号做 compare-and-set。

### 5.4 状态存储职责与写入一致性

- LangGraph Checkpointer 保存图执行所需的短期状态和恢复位置；任务、商机、证据、审核和 CRM 同步状态以业务表为准。避免把大段网页内容或整批历史候选无限累积进 checkpoint。
- 首期建议优先统一使用 PostgreSQL 保存 Agent 业务数据和 LangGraph checkpoint（可用独立 schema/表空间隔离）；Redis 用于缓存、限流或短期协调，不作为唯一业务事实来源。若采用其他 checkpoint 后端，需验证备份、恢复、并发写入和状态版本兼容。
- 每次外部副作用前先持久化命令/幂等键。建议用事务型 outbox 将审核通过事件与 CRM 同步任务可靠投递；消费者按幂等键处理并记录 `PENDING/SUCCEEDED/FAILED`、外部记录 ID 和可重试错误。数据库提交与外部 CRM 调用无法构成单一事务，应以可重放命令和对账处理不确定结果。
- 幂等键建议由租户、商机稳定去重键、目标 CRM 和操作类型组成；定义唯一约束、有效期和“同键不同请求体”的冲突行为。不要只依赖队列去重或 LangGraph checkpoint 避免重复副作用。
- Graph state 和 schema 需要版本号。checkpoint 恢复前校验状态版本；不兼容时走明确迁移或新任务重建，并保留原任务关联。

## 6. API 设计

### 6.1 创建任务

`POST /internal/lead-agent/tasks`

该接口仅供 Spring Boot 等已认证服务调用。`tenant_id`、创建者和审核人身份必须来自可信的服务间身份上下文；若请求体保留 `tenant_id`，Agent 必须与调用者授权范围比对，不得直接信任。创建任务需支持 `Idempotency-Key`，防止调用超时后的重复创建。

请求体：

```json
{
  "tenant_id": "tenant-001",
  "target_profile": {},
  "max_candidates": 50,
  "sources": ["search", "company_api"],
  "require_human_review": true
}
```

响应：

```json
{
  "task_id": "task-20261203-001",
  "status": "QUEUED"
}
```

`thread_id`/Graph run ID 属于内部执行标识，通常不返回给前端；查询和操作以 `task_id`、审核项 ID 为业务标识。

### 6.2 查询任务

`GET /internal/lead-agent/tasks/{task_id}`

返回任务状态、进度、候选数、待审核数、失败数和最近事件。不要直接返回模型原始思维链，只返回必要的判断依据和证据摘要。

### 6.3 查询审核项

`GET /internal/lead-agent/tasks/{task_id}/review-items`

支持按分数、行业、地区、状态和风险标记筛选。

### 6.4 提交审核

`POST /internal/lead-agent/review-items/{item_id}/decision`

请求体：

```json
{
  "decision": "approved",
  "comment": "确认进入销售线索池",
  "crm_action": "create_or_update"
}
```

接口必须校验：用户权限、租户归属、审核项当前版本和幂等键。

### 6.5 取消或恢复任务

```text
POST /internal/lead-agent/tasks/{task_id}/cancel
POST /internal/lead-agent/tasks/{task_id}/resume
POST /internal/lead-agent/tasks/{task_id}/retry
```

取消、恢复和重试接口均需鉴权、租户归属校验和状态前置条件。`resume` 只用于确有暂停的 Graph 执行；普通审核项决策不恢复整批任务。`retry` 需指定失败范围/节点或创建关联重试任务，不能静默重跑已成功的副作用。恢复时校验原任务 checkpoint 与状态 schema 版本；不兼容时执行迁移或创建关联新任务，不直接强行恢复。

## 7. 模型与提示词策略

### 7.1 模型分层

| 场景 | 建议模型能力 |
|---|---|
| 查询词生成 | 快速、低成本模型 |
| 字段抽取 | 支持结构化输出的稳定模型 |
| 语义匹配 | 中等能力模型，要求输出证据 |
| 复杂归因 | 高能力模型，仅处理少量候选 |

模型通过配置注入，不将模型名称硬编码到节点中。每次调用记录模型名称、版本、输入摘要、耗时、Token 和错误类型，但不记录不必要的敏感原文。

### 7.2 提示词要求

- 明确要求只根据输入证据判断，不允许补写缺失事实。
- 缺失字段输出 `null` 或 `missing_fields`，不能猜测。
- 输出必须符合 JSON Schema/Pydantic 模型。
- 判断结果必须带证据引用或来源 URL。
- 提示词以版本号管理，结果记录 `prompt_version`。

## 8. 失败处理与可靠性

### 8.1 错误分类

| 错误类型 | 处理方式 |
|---|---|
| 网络超时 | 指数退避重试，超过上限后跳过该来源 |
| 429 限流 | 按 `Retry-After` 延迟，并降低并发 |
| 内容为空 | 标记来源无效，不进入 LLM 抽取 |
| 结构化输出失败 | 重新请求一次，仍失败则进入人工复核 |
| 模型服务异常 | 切换备用模型或暂停任务 |
| CRM 写入失败 | 保留待同步状态，不重复创建 |
| 去重冲突 | 进入人工合并队列 |
| 权限或租户错误 | 立即终止，不重试 |

### 8.2 重试规则

- 单节点默认最多重试 3 次。
- 每个外部工具调用设置连接超时和读取超时。
- 任务级重试不能绕过已完成的幂等节点。
- CRM 写入使用业务幂等键，不能只依赖网络重试。
- 达到任务预算后进入 `PARTIAL_COMPLETED`，输出已确认结果和失败清单。

### 8.3 预算控制

任务至少设置以下预算：

- 最大候选数。
- 最大搜索次数。
- 最大网页请求数。
- 最大 LLM 调用数。
- 最大 Token 或费用。
- 最大执行时长。

任何预算达到上限后，任务应停止继续扩张，并给出明确的终止原因。

## 9. 安全、合规和权限

1. 仅访问公开数据或已授权的数据源，遵守目标网站服务条款、robots 规则和 API 限制；为每个数据源登记授权依据、允许用途、限频、字段范围和责任人。
2. 不绕过登录、验证码、付费墙或访问控制。
3. 个人联系方式只在有合法来源和业务必要性时保存；默认脱敏展示。首期明确不采集的个人字段、来源证明、访问角色和删除/纠正流程。
4. 所有任务、商机和审核数据带租户标识，禁止跨租户检索。
5. CRM 写入需要独立权限，例如 `lead:review` 和 `lead:crm-write`。
6. 外部 API 密钥使用密钥管理系统或环境配置注入，不写入提示词、日志和数据库明文。
7. 对 URL、网页文本和第三方返回内容做提示词注入防护，外部内容只能作为不可信数据，不能改变系统指令。
8. 记录来源和操作审计，支持删除、纠正和数据保留期限管理。对任务状态、checkpoint、证据摘要、日志和备份分别定义保留期及到期删除策略；删除商机时定义 CRM 侧是否同步删除或仅解除关联。

## 10. 可观测性

每个任务建立统一 `trace_id` 和 `task_id`，至少记录：

- 当前节点、开始时间、结束时间和耗时。
- 外部工具名称、请求结果、状态码和重试次数。
- LLM 模型、Token、费用估算和结构化解析结果。
- 候选数、匹配数、评分分布、审核通过率和 CRM 写入成功率。
- 错误类型、失败来源和最终状态。

推荐指标：

```text
lead_agent_task_success_rate
lead_agent_task_duration_seconds
lead_agent_source_error_rate
lead_agent_extraction_valid_rate
lead_agent_review_approval_rate
lead_agent_crm_upsert_success_rate
lead_agent_duplicate_rate
lead_agent_cost_per_qualified_lead
```

不记录模型隐式思维链；仅记录可供业务复核的结论、证据和简短原因。

## 11. 工程目录建议

```text
lead-agent/
├── app/
│   ├── main.py
│   ├── api/
│   │   ├── tasks.py
│   │   └── reviews.py
│   ├── graph/
│   │   ├── state.py
│   │   ├── nodes.py
│   │   ├── edges.py
│   │   └── workflow.py
│   ├── models/
│   │   ├── profile.py
│   │   ├── lead.py
│   │   └── review.py
│   ├── tools/
│   │   ├── search.py
│   │   ├── company_data.py
│   │   ├── webpage.py
│   │   └── crm.py
│   ├── services/
│   │   ├── deduplication.py
│   │   ├── scoring.py
│   │   ├── policy.py
│   │   └── audit.py
│   ├── prompts/
│   │   ├── query_plan_v1.txt
│   │   ├── extraction_v1.txt
│   │   └── matching_v1.txt
│   └── config.py
├── tests/
│   ├── graph/
│   ├── tools/
│   ├── services/
│   └── fixtures/
├── migrations/
├── pyproject.toml
└── README.md
```

## 12. 分阶段实施计划

### Phase 0：技术 PoC

目标：验证 LangGraph 状态可持久化恢复，并验证审核项独立决策和 CRM 写入命令可幂等重放。

范围：

- 使用固定假数据，不接真实搜索。
- 实现 `search -> extract -> match -> score -> persist_review_items -> human_review(interrupt)`。
- 通过 API 提交逐条审核决策；所有审核项有决定后恢复 Graph，并验证 CRM 命令的幂等处理。
- 使用一个模型和一个本地 checkpoint 存储。
- 编写节点单测和一次完整流程测试。

验收：任务状态和审核项状态独立；checkpoint 恢复及队列重复投递不会重复业务写入；模型输出不符合 Schema 时能被拒绝；取消与在途 CRM 写入有明确、可审计结果。

### Phase 1：单数据源闭环

范围：

- 接入一个搜索或授权企业数据 API。
- 增加 URL 规范化、公司去重和证据保存。
- 提供审核列表和审核接口。
- 接入一个 CRM 的测试环境。

验收：输入一个 ICP，能够产出可审核商机；审核通过后 CRM 幂等写入。

### Phase 2：可靠性和业务集成

范围：

- 接入已选定的 PostgreSQL checkpoint 与 Agent 业务表；Redis 仅在需要缓存/限流时引入。
- 增加异步队列、重试、预算、取消和恢复。
- 接入 Spring Boot 用户、租户、权限和 CRM API。
- 增加审计、指标和告警。

验收：任务异常可恢复，跨租户访问被拒绝，CRM 重试不产生重复记录。

### Phase 3：多数据源和定时发现

范围：

- 增加多个数据源 Adapter。
- 支持定时任务和增量发现。
- 增加历史商机变化检测和信号过期处理。
- 建立离线评测集，持续评估匹配准确率和商机转化率。

验收：新增数据源不修改核心 Graph；可对不同来源、模型和评分规则做效果对比。

## 13. 测试与验收标准

### 13.1 单元测试

- ICP 解析和字段校验。
- URL 和企业名称标准化。
- 去重键生成。
- 规则评分和等级计算。
- CRM Adapter 的幂等行为。
- 错误分类和重试策略。

### 13.2 集成测试

- LangGraph 节点串联。
- checkpoint 保存和恢复。
- 审核项逐条决策、版本冲突和幂等重放；需要暂停的单项 Graph interrupt/resume。
- 搜索服务超时和限流处理。
- CRM 创建、更新和重复提交。
- Spring Boot 与 Agent 服务的租户和权限传递。

### 13.3 业务验收指标

第一期不以“生成了多少条记录”为唯一指标，至少关注：

- 有效商机率。
- 人工审核通过率。
- 重复商机率。
- 来源可追溯率。
- CRM 写入成功率。
- 单条有效商机成本。
- 从任务开始到可审核结果的 P95 时延。

业务指标应给出定义、分母、统计窗口和首期目标。开发前至少建立一批人工标注的 ICP/候选/证据样本，明确“有效商机”的判定标准和最低可接受的审核通过率、重复率、来源可追溯率及单条成本；样本不够时先作为基线采集，不把未校准的模型分数当成验收结论。

## 14. 关键决策与待确认事项

### 14.1 已建议决策

| 事项 | 建议 |
|---|---|
| Agent 运行方式 | 独立 Python 服务，通过内部 API 集成现有 Spring Boot |
| 编排方式 | 单 Graph 优先，多 Agent 暂缓 |
| 数据判断 | 规则优先，LLM 辅助 |
| CRM 写入 | 人工审核后幂等 upsert |
| 联系人触达 | 第一阶段不自动触达 |
| 状态存储 | LangGraph checkpoint + 业务表分离 |
| 外部数据 | 优先授权 API 和公开数据 |

### 14.2 开发前必须确认

- 首个目标行业和客户画像字段。
- 首个搜索或企业数据源及其授权方式。
- CRM 类型、字段映射和写入权限。
- 现有 Spring Boot 的租户、用户和权限接口。
- 模型供应商、可接受成本和数据出境要求。
- 商机和来源数据的保留期限。
- 前端 API 入口、服务间认证方式，以及审核人/租户身份的可信传递方式。
- 任务队列、Worker 部署方式、并发和限流上限；复用现有设施还是引入新组件。
- Agent 业务库与 checkpoint 的实际数据库、备份恢复和状态 schema 迁移方案。
- 审核是逐项独立决策还是批量决策；补充信息、合并、部分完成和取消的状态语义。
- CRM Adapter 由 Python 调用 Spring 内部 API，还是由 Spring Boot 直接执行；CRM API 的幂等与结果查询能力。
- 有效商机定义、首期人工评测集和业务验收指标目标。

上述边界确认前，目录和类名只作为示意，不应视为已冻结的服务拆分或存储选型。

## 15. 第一版最小实现清单

第一版建议只实现以下内容：

```text
[ ] LeadAgentState
[ ] validate_input 节点
[ ] 一个 SearchTool
[ ] extract_node
[ ] match_node
[ ] score_node
[ ] persist_review_items 节点
[ ] human_review interrupt/resume 节点
[ ] 逐项审核决策 API
[ ] 幂等 CRM 写入命令与结果记录
[ ] checkpoint 持久化
[ ] 任务查询接口
[ ] 审核提交接口
[ ] 去重和幂等测试
```

第一版完成标准：

> 给定一个结构化客户画像，系统从一个合法数据源获取候选企业，产出带来源证据和评分原因的商机列表；人工审核通过后能够安全、可重复地写入 CRM。

