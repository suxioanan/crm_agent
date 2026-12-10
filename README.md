# 商机获取 Agent PoC

基于设计文档 Phase 0 的可运行原型：固定候选数据经 LangGraph 完成校验、抽取、匹配和评分，持久化审核项后在人工审核节点暂停；审核 API 逐条接收决定，全部决定提交后恢复 Graph，并通过幂等 CRM 命令写入模拟 CRM。

## 环境

- Python 3.12+

```bash
python3.12 -m venv build/venv
source build/venv/bin/activate
python -m pip install -r requirements.lock
python -m pip install -e . --no-deps
```

## 运行

启动本地 API。创建任务会持久化到本地 SQLite 队列并立即返回；另开终端运行 Worker：

```bash
lead-agent serve --db ./build/data/lead-agent.sqlite --checkpoint ./build/data/checkpoints.sqlite
```

```bash
lead-agent worker --db ./build/data/lead-agent.sqlite --checkpoint ./build/data/checkpoints.sqlite
```

运行固定数据演示：

```bash
lead-agent demo --db ./build/data/lead-agent.sqlite --checkpoint ./build/data/checkpoints.sqlite
```

运行测试：

```bash
pytest
```

API 文档可在服务启动后访问 `/docs`。PoC 的 API 暂不包含生产级认证；正式接入前需由 Spring Boot 代理并传递可信的租户和用户身份。

创建任务和审核 API 支持 `Idempotency-Key`；审核还支持 `expected_version` 乐观锁。Worker 从租约队列领取任务，租约过期后可重领，失败最多重试三次。CRM 命令也使用租约和 Worker 所有权校验；过期请求结果标为未知并用同一个 CRM 幂等键重放。任务取消会阻止尚未派发的 CRM 命令；已派发的 CRM 请求允许完成并记录结果。

默认路径可通过环境变量配置：

```bash
LEAD_AGENT_DB_PATH=build/data/lead-agent.sqlite
LEAD_AGENT_CHECKPOINT_PATH=build/data/checkpoints.sqlite
LEAD_AGENT_HOST=127.0.0.1
LEAD_AGENT_PORT=8000
LEAD_AGENT_WORKER_POLL_SECONDS=2.0
LEAD_AGENT_MODEL_PROVIDER=deepseek
LEAD_AGENT_MODEL=deepseek-chat
LEAD_AGENT_MODEL_TIMEOUT_SECONDS=60
LEAD_AGENT_MODEL_MAX_CALLS_PER_TASK=50
LEAD_AGENT_MODEL_MAX_OUTPUT_TOKENS=2048
LEAD_AGENT_TASK_MAX_EXECUTION_SECONDS=300
LEAD_AGENT_LLM_EXTRACTION_ENABLED=false
# 在 .env 或进程环境中配置一个供应商密钥：
DEEPSEEK_API_KEY=
# 切换到 chatgpt 时改为配置 OPENAI_API_KEY。
```

运行 `lead-agent model-check` 可检查当前配置的模型服务。统一的 `ModelProvider` 接口使用 LangChain
`ChatOpenAI` 和 `with_structured_output`，DeepSeek 与 ChatGPT 通过各自兼容 OpenAI 的端点调用。
将 `LEAD_AGENT_LLM_EXTRACTION_ENABLED` 设为 `true` 后，Graph 信息抽取节点使用模型抽取公司事实并校验
结构；来源域名和证据始终保留数据源原值。默认关闭模型抽取，避免任务执行时产生未预期费用。画像匹配
和商机评分仍由确定性规则完成。

每个任务的 LLM 调用数受 `LEAD_AGENT_MODEL_MAX_CALLS_PER_TASK` 限制，耗尽后任务以失败终态结束且不进入队列重试。
执行时限从 Worker 首次领取任务开始计算，重试沿用同一截止时间；每个节点在调用来源、模型和持久化前检查取消与时限。
临时错误从 LangGraph checkpoint 恢复，已成功的逐条模型抽取按任务缓存，重试不会重复调用这些候选。
任务记录包含模型调用数、失败数、输入/输出 Token、耗时和用量缺失次数。离线抽取评测工具位于
`lead_agent.evaluation`，fixture 位于 `tests/fixtures/extraction_cases.json`；测试通过 mock Provider 执行，
评测模块本身不会自动读取密钥或调用真实供应商。可通过 `evaluate_extraction(cases, provider)` 运行并用
`write_evaluation_report(report, path)` 保存 JSON 指标报告。

Graph 搜索节点通过 LangChain `candidate_search` 工具调用 `CandidateSource`。工具校验 ICP 结构和候选数上限；
fixture 与后续真实来源 Adapter 共用该边界。
候选域名、官网和证据 URL 在入库前规范化；同租户相同域名映射到同一商机 ID。每个任务的审核项保存当次候选、匹配和评分快照，来源证据按任务追加记录，后续补充不会覆盖旧审核项。

审核项持久化后，Graph 在 `human_review` interrupt 节点暂停并保存 checkpoint。每项通过、拒绝、补充信息或合并
决定后继续等待；同一任务的所有审核项都有决定时，审核服务恢复 Graph。checkpoint schema 当前为 v2，旧版本
checkpoint 会被拒绝恢复。补充信息通过公司域名和请求字段创建定向任务。重复商机通过审核项提交合并请求，另一个
显式确认/拒绝 API 才会更新本地合并关系；当前不声称已修改远程 CRM。CRM 命令仍在 Graph 外异步执行。

审核列表支持 `min_score`、`max_score`、`industry`、`region`、`status`、`risk_flag`、`limit` 和 `offset`
查询参数。API 接受 `X-Trace-Id`，无效或缺省时生成新 ID，并通过响应头返回；任务创建时会保存该 ID，Worker
事件日志会继续使用它。日志不包含请求体和密钥。

## 当前边界

- 数据源和 CRM 均为固定 fixture/本地模拟，不访问外网或真实 CRM。
- Agent 业务记录使用 SQLite，LangGraph checkpoint 使用本地 SQLite；生产环境需按设计文档迁移到已确认的持久化方案。
- 审核项按版本做乐观锁；CRM 命令在本地数据库中持久化，模拟 CRM 按幂等键去重。
- Graph 在人工审核期间通过 interrupt/checkpoint 暂停；所有审核项有决定后由审核服务恢复。
- 已实现基于 LangChain 的 DeepSeek/ChatGPT 结构化输出适配器和 `model-check` 命令；信息抽取节点可通过配置启用模型，匹配与评分仍使用确定性规则。
- 搜索已通过 LangChain `candidate_search` 工具调用 `CandidateSource`；当前仍使用固定 fixture，真实数据源尚未部署。`CrmAdapter` 也已定义可注入契约，当前为内存模拟。
