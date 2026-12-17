# CRM Agent · LangGraph 本地工作台

运行模式由 `IS_MOCK` 控制。默认 `true` 保留本地工作台和业务模拟，`false` 仅启动正式推理 API 与 Worker。切换后重启两端。详见 [运行模式与正式推理接口](docs/运行模式与正式推理接口.md)。正式模式支持按线程补证、已确认评分继承和任务 / GAP 动态复检，见 [模拟 Go 客户端](examples/mock_go.py)。以下为本地调试说明。

Web 和 Go 共用 [PPVVCC 核心图](src/lead_agent/agents/ppvvcc/graph.py) 与 LangChain 模型调用。工作台选择 **PPVVCC Agent** 可调试完整业务流程，选择 **PPVVCC · 正式快照调试** 可用单次脱敏请求核对正式推理路径。运行 `python -m pytest tests/test_shared_graph.py` 验证调用参数、节点顺序和结果。

[Agent 分包与多人开发指南](docs/Agent自动注册与通用调试.md)

默认打开 Agent 调试列表，可选择 [PPVVCC Agent](docs/PPVVCC本地调试.md)、企业线索发现或报价复核。新增业务图请看 [Agent 自动注册与通用调试](docs/Agent自动注册与通用调试.md)。Python StateGraph 定义业务流程，Worker 执行，React 读取编译图与实际运行记录。升级时请同时重启 API 和全部 Worker。

## 企业线索发现

基于设计文档 Phase 0 的可运行原型：固定候选数据经 LangGraph 完成校验、抽取、匹配和评分，持久化审核项后在人工审核节点暂停；审核 API 逐条接收决定，全部决定提交后恢复 Graph，并通过幂等 CRM 命令写入模拟 CRM。

## 旧版工作流（保留兼容，暂停扩展）

P1/P2 新增发布版子流程、串并行循环、并行分支、知识检索、云客业务节点、调用重试和兜底，以及模型、Prompt、知识库、评测集版本、批次评测和 Token 成本。使用说明见 [工作流扩展](docs/工作流扩展.md)。

打开“旧版工作流”，选择“新建空白工作流”或“使用线索模板”。支持开始、结束、工具、条件、人工审批、大模型、Agent 和 HTTP。Agent 在节点右侧选择，备选项取自已注册且实现调用契约的服务端 Agent。企业线索模板使用样本数据，按入队时已发布的线索版本筛选，不产生业务写入。

工作流草稿、发布快照由 workflow_version 区分，studio_job 记录任务。普通分支只走一条路径。首次执行默认使用模拟 HTTP 和模型响应。真实外部调用必须主动勾选，配置及升级步骤见 [启动说明](启动说明.txt)。通用工作流审批入口在“工作流管理 → 运行记录”。

## 统一工作台和任务队列

工作台首页直接打开“线索编排”。七个核心步骤保持顺序，可加入条件分支、置信度筛选、分数筛选和排名限制，配置抽取提示词、模型策略与搜索上限。草稿允许暂时断线，执行前校验所有分支。测试运行使用样本企业及模拟 CRM。

发布仅影响当前租户后续新任务。Worker 根据任务提交时的快照构建 LangGraph。历史版本可载入为草稿后再发布。升级至 0009 前请先停服务并备份，自动初始化关闭时执行 `lead-agent db-upgrade`。

日常使用启动两个进程。详细步骤和停止方法见 [启动说明.txt](启动说明.txt)。

```powershell
# 终端 A，安装前端依赖、构建并启动统一 API。后续没有前端改动时可去掉 -Build。
.\start-workbench.ps1 -Build
# 终端 B，使用相同的 .env.local
.\.venv\Scripts\lead-agent.exe worker
```

- [工作台](http://127.0.0.1:8000/) 和 [Swagger](http://127.0.0.1:8000/docs) 共用 FastAPI。脚本和 `lead-agent serve` 二选一。
- 业务请求和调试任务都由 Worker 领取。审核及恢复接口保存决定并把恢复指令放回队列。CLI 的 `demo` 提交离线调试任务后退出。
- 默认只向本机展示 `LEAD_AGENT_WORKBENCH_TENANT=demo-tenant` 的记录。业务任务只读，调试任务使用独立的数据命名空间、内置来源和模拟 CRM。
- 运行历史支持按执行模式、任务 ID、Trace ID、行业搜索。事件与模型响应保存在业务库，回放不执行推理。请仅在受信任环境使用，业务 API 尚未接入企业用户认证。
- 配置模型和 `LEAD_AGENT_LLM_EXTRACTION_ENABLED=true` 后同时重启两端。业务抽取会使用模型，线索调试可切换为离线。PPVVCC V2 需要启用模型，按本单商机与活动生成六维建议，任务与 GAP 分开复检。
- 原工作台的 `build/workbench` 数据保持原位。升级前的业务任务标为 legacy，缺少历史节点快照。旧 20350 服务不再需要。
- 前端开发时先启动统一服务，再在 frontend 目录运行 `npm.cmd ci` 和 `npm.cmd run dev`。Vite 将 /api 代理到 127.0.0.1:8000。

## 环境

- Python 3.12（项目约束为 >=3.12 且 <3.13）

### Windows 快速开始

从项目根目录执行。已有 .venv 时可跳过第一行。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-studio.lock -e ".[dev,studio]"
.venv\Scripts\lead-agent.exe demo
```

仅运行 API 和 Worker 时可安装 requirements.lock，再以可编辑模式安装项目。

### Linux 环境

```bash
python3.12 -m venv build/venv
source build/venv/bin/activate
python -m pip install -r requirements.lock
python -m pip install -e . --no-deps
```

## 数据库选择与初始化

从项目根目录启动 API 和 Worker。进程环境变量优先，其次是 `.env.local`，最后是 `.env`。
参考 [.env.example](.env.example) 编辑本机 `.env.local`，该文件已被 Git 忽略。请勿把口令写入受版本管理的文件。
工作台与业务服务共用数据库，只有官方 Studio 使用独立样本库。

### 本机 SQLite

默认值如下。两个路径分别保存业务数据和工作流进度。

```dotenv
DB_TYPE=sqlite
LEAD_AGENT_DB_PATH=build/data/lead-agent.sqlite
LEAD_AGENT_CHECKPOINT_PATH=build/data/checkpoints.sqlite
DB_AUTO_INIT=true
```

### MySQL 和 PostgreSQL

先在数据库服务器上建立独立数据库和账户。使用 MySQL 时选择 utf8mb4。将以下字段改为实际环境值。

```dotenv
DB_TYPE=mysql
DB_HOST=127.0.0.1
DB_PORT=3306
DB_NAME=crm_agent
DB_USERNAME=agent
DB_PASSWORD='CHANGE_ME'
DB_POOL_SIZE=10
DB_MAX_OVERFLOW=20
DB_AUTO_INIT=true
```

PostgreSQL 使用 `DB_TYPE=pgsql` 或 `postgresql`，端口通常为 5432。留空 DB_PORT 会按数据库类型选择 3306 或 5432。
DB_PASSWORD 填原文，无需 URL 编码。密码中有空格或 # 时使用外侧单引号。连接池上限按进程计算，示例允许 10 个常驻连接和 20 个额外连接。
每个业务进程还有独立的检查点连接。SQLite 使用文件连接，无需账户密码和服务端连接池。

旧版 `LEAD_AGENT_DB_TYPE` 和 `LEAD_AGENT_DATABASE_URL` 仍可使用。连接串与分项配置二选一，同一配置来源中连接串优先，
类型须匹配。旧版 URL 中的特殊字符仍需百分号编码。切换数据库前请停止 API 和 Worker，修改配置后统一重启。
切换后不会复制历史数据，服务端模式下不要传入 `--db` 或 `--checkpoint`。

### 选一种初始化方式

1. **启动自动升级**。默认 `DB_AUTO_INIT=true`，启动 API、Worker 或 demo 时应用尚未执行的业务迁移并初始化 LangGraph 检查点。服务账号需要相应的建表、索引和改表权限。
2. **显式升级**。生产环境可设置 `DB_AUTO_INIT=false`。先备份旧库，再用有 DDL 权限的部署账户运行下方命令，完成后换回业务账户。该命令同时处理业务表和检查点，允许重复执行。自动初始化关闭时，常规服务只核对版本和必需表，缺少初始化时启动失败，不会自行建表。
3. **空库手工导入**。对照下表按顺序执行两个脚本，遇到错误立即停止。脚本中已写入版本记录。它们只用于当前锁定依赖版本的空库，请勿重复导入或在已有数据的库上执行。导入成功后可使用 `DB_AUTO_INIT=false`。

```powershell
.venv\Scripts\lead-agent.exe db-upgrade
```

| 数据库 | 第一步 · 业务表 | 第二步 · LangGraph 检查点 |
| --- | --- | --- |
| MySQL 8.0.40 | [01_init.sql](sql/mysql/01_init.sql) | [02_checkpoint.sql](sql/mysql/02_checkpoint.sql) |
| PostgreSQL 16 | [01_init.sql](sql/postgresql/01_init.sql) | [02_checkpoint.sql](sql/postgresql/02_checkpoint.sql) |
| SQLite | [01_init.sql](sql/sqlite/01_init.sql) | [02_checkpoint.sql](sql/sqlite/02_checkpoint.sql) |

MySQL 和 PostgreSQL 的两个脚本在同一数据库执行。SQLite 第一个脚本导入 LEAD_AGENT_DB_PATH，第二个脚本导入 LEAD_AGENT_CHECKPOINT_PATH。
服务端通过 agent_write_lock 固定行串行化领取任务及提交审核等短事务，高并发部署前应压测写入竞争。

### 版本管理

[业务表迁移目录](src/lead_agent/migrations/versions) 由 Alembic 管理，初始版本为 0001，当前版本为 0009，版本记录在 alembic_version。0007 新增 pp_role_event，承载本地调试的联系人角色版本。0008 新增 pp_cycle_event，按租户与商机保存已确认评分及执行进度。0009 新增 pp_yunke_head，用于云客增量复检。详见 [P5 实测](docs/PPVVCC-P5主攻核实与自动复检-20261216.md) 和 [P4 实测](docs/PPVVCC-P4跨周期复检对比-20261216.md)。
首次升级会接管原有表，并为旧 SQLite 文件补齐历史字段。基线禁止通过 downgrade 清空已有表，回退请使用备份。
LangGraph 的服务端版本由 checkpoint_migrations 独立维护，SQLite 由 SqliteSaver 维护。
后续结构变更应保留历史基线，在 business_schema 中定义目标结构并添加新迁移，评审后同步更新空库脚本。
直接运行 Alembic 只处理业务表，完整部署使用 db-upgrade。

```powershell
# 查看代码中的最新版本，不连接数据库
.venv\Scripts\alembic.exe heads
# 两个终端分别启动
.venv\Scripts\lead-agent.exe serve
.venv\Scripts\lead-agent.exe worker
```

## 工作流可视化

### 第一阶段 · 生成流程图

[交互式中文流程图](docs/lead-discovery.html) 可在浏览器中直接打开。点击节点查看输入、处理、输出和示例。
[Mermaid 流程图](docs/lead-discovery.md) 展示了 7 个业务节点、正常路径和 6 条取消分支。
修改工作流后使用以下命令重新生成，导出过程不读取业务数据、不执行推理。

```powershell
.venv\Scripts\lead-agent.exe graph
.venv\Scripts\lead-agent.exe graph -o docs/lead-discovery.html
.venv\Scripts\lead-agent.exe graph -o build/lead-discovery.mmd
```

HTML 按当前单主线布局展示，业务说明由 `diagram.py` 的 NOTES 维护。新增多路业务分支时可直接导出 Mermaid，再调整 HTML 布局。

### 第二阶段 · LangSmith Studio 本地调试

```powershell
.\start-studio.ps1
# 也可以直接执行
.venv\Scripts\langgraph.exe dev --host 127.0.0.1 --port 20349
```

两个启动方式任选其一。[本地服务检查](http://127.0.0.1:20349/ok) 正常后打开
[Studio](https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:20349)，按页面提示登录并允许访问本地网络。
[本地 API 文档](http://127.0.0.1:20349/docs) 可独立使用。开发服务器只监听本机，前台启动时按 Ctrl+C 停止。

1. 选 `lead_discovery` 并新建线程。输入框选择 JSON 模式，提交下面的画像。
2. 调试专用的 `prepare_sample` 创建新任务，随后复用 7 个业务节点。查看每步的状态差异，重点看 candidates、matched_candidates、scored_candidates 和 review_item_ids。
3. 两家样本匹配后会在 `human_review` 暂停。在恢复操作的 Resume 值中填写 `{"review_complete": true}`，确认 review_complete 变为 true。
4. 新建线程，把地区改为仅上海，观察匹配数从两家变为一家。将行业换成金融，观察无候选时直接结束。
5. 仅需运行到某个节点时，可设置节点中断，在暂停点查看和修改状态后继续运行。参见 [Studio 官方文档](https://docs.langchain.com/langsmith/studio)。

```json
{
  "target_profile": {
    "industry": ["制造业", "物流"],
    "regions": ["上海", "江苏"]
  }
}
```

Studio 仅使用内置企业样本与 `build/studio/samples.sqlite`，由调试服务器管理检查点，默认关闭远程追踪。
恢复值模拟业务服务发出的放行信号，不替代正式审核，不同步 CRM。请只提交模拟数据。
正式任务请用 API 和 Worker，二者使用上方配置的数据库。Studio 中的调试线程与正式任务互相隔离。
Studio 只调试内置图。本地工作台可视化编排的规则由 `src/lead_agent/agents/lead_discovery/workflows.py` 校验，新增业务节点类型需在 Python 中实现并注册。

### 回归验证

```powershell
.venv\Scripts\python.exe -m pytest
```

默认使用临时 SQLite。另设 `LEAD_AGENT_TEST_DATABASE_URL` 后运行 `tests/test_storage_graph.py` 可验证服务端存储。
测试会消费队列、写审核项并处理 CRM 命令，只能指向没有其他任务的独立测试库，不能使用业务库。

## 运行

以下为 SQLite 显式指定文件的示例，两个终端分别运行 API 和 Worker。

```bash
lead-agent serve --db ./build/data/lead-agent.sqlite --checkpoint ./build/data/checkpoints.sqlite
```

```bash
lead-agent worker --db ./build/data/lead-agent.sqlite --checkpoint ./build/data/checkpoints.sqlite
```

提交离线演示（另需运行 Worker）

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
`ChatOpenAI` 和 `with_structured_output`，DeepSeek、ChatGPT 和 Qwen 使用 OpenAI 兼容端点。选择 qwen 时必须提供 LEAD_AGENT_MODEL、LEAD_AGENT_MODEL_BASE_URL 和 QWEN_API_KEY，真实密钥只在进程环境或本地 .env.local 设置。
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
决定后继续等待；同一任务的所有审核项都有决定时，审核服务将恢复指令入队，由 Worker 恢复 Graph。checkpoint schema 当前为 v2，旧版本
checkpoint 会被拒绝恢复。补充信息通过公司域名和请求字段创建定向任务。重复商机通过审核项提交合并请求，另一个
显式确认/拒绝 API 才会更新本地合并关系；当前不声称已修改远程 CRM。CRM 命令仍在 Graph 外异步执行。

审核列表支持 `min_score`、`max_score`、`industry`、`region`、`status`、`risk_flag`、`limit` 和 `offset`
查询参数。API 接受 `X-Trace-Id`，无效或缺省时生成新 ID，并通过响应头返回；任务创建时会保存该 ID，Worker
事件日志会继续使用它。日志不包含请求体和密钥。

## 源码阅读

| 顺序 | 文件                                                         | 重点                |
| ---- | ------------------------------------------------------------ | ------------------- |
| 1    | [settings.py](D:/workspace/crm_agent/src/lead_agent/settings.py) | 项目配置            |
| 2    | [schemas.py](D:/workspace/crm_agent/src/lead_agent/agents/lead_discovery/schemas.py) | DTO、实体、状态定义 |
| 3    | [api.py](D:/workspace/crm_agent/src/lead_agent/api.py)       | Controller 接口     |
| 4    | [service.py](D:/workspace/crm_agent/src/lead_agent/service.py) | 业务调度            |
| 5    | [graph.py](D:/workspace/crm_agent/src/lead_agent/agents/lead_discovery/graph.py)   | LangGraph 核心编排  |
| 6    | [llm.py](D:/workspace/crm_agent/src/lead_agent/llm.py)       | LangChain 模型调用  |
| 7    | [tools.py](D:/workspace/crm_agent/src/lead_agent/agents/lead_discovery/tools.py)   | Tool 工具封装       |
| 8    | [repository.py](D:/workspace/crm_agent/src/lead_agent/repository.py) | 数据持久化和事务    |

## 当前边界

- 数据源和 CRM 均为固定 fixture/本地模拟，不访问外网或真实 CRM。
- 业务记录和 LangGraph 检查点支持 SQLite、PostgreSQL 和 MySQL。已有 SQLite 文件保留原表结构兼容升级逻辑。
- 审核项按版本做乐观锁；CRM 命令在本地数据库中持久化，模拟 CRM 按幂等键去重。
- Graph 在人工审核期间通过 interrupt/checkpoint 暂停；所有审核项有决定后由 Worker 恢复。
- 已实现基于 LangChain 的 DeepSeek/ChatGPT 结构化输出适配器和 `model-check` 命令；信息抽取节点可通过配置启用模型，匹配与评分仍使用确定性规则。
- 搜索已通过 LangChain `candidate_search` 工具调用 `CandidateSource`；当前仍使用固定 fixture，真实数据源尚未部署。`CrmAdapter` 也已定义可注入契约，当前为内存模拟。
