# PPVVCC Agent 从 P1 到 P5 的职责划分与迁移建议

本次按 V4 目标架构审阅 [PPVVCC V2 的 WorkroomAgent](../src/lead_agent/agents/ppvvcc/agent.py) 及其依赖。下文描述建议边界，现有实现仍可用于本地回放。旧版 src/lead_agent/agents/ppvvcc_v1/graph.py 不在本清单内。

**建议把 Python 的生产交付物限定为可复核的分析提案和执行回执。** 业务系统提供获准使用的证据和上一轮正式状态。即使清空 Python 的实验数据，销售也应能在 COS 找回最新确认分、主 GAP 和计划，在 ATL 找回任务与验收记录。

## 1. 先按 V4 确认谁做决定

| V4 调用步骤 | 主责方 | 权限边界 |
|---|---|---|
| 01～03 | 网关、DATA、Knowledge、COS | 网关识别操作者，DATA 提供受权来源与媒体版本，COS 提供项目关系和业务版本，Knowledge 构建证据快照并记录覆盖范围。 |
| 04～05 | Go 调用方、FastAPI、Worker | Go 分配业务请求号，Python 幂等受理并返回运行号。Worker 领取执行任务，不获得正式业务库写权限。 |
| 06～08 | LangGraph、LangChain、Python 规则 | 组织上下文，抽取事实，按量表给出建议，附支持与反对依据、待核实项、行动草稿。 |
| 09～10 | Knowledge、COS、ATL | Knowledge 核验原文，COS 校验业务版本、保存审核决定并投递计划，ATL 幂等接单。 |
| 11～13 | Knowledge、Python、ATL、COS | 新证据由 Go 核权后触发。Python 可恢复分析或重新运行并返回复检建议。ATL 确认任务成果，COS 独立确认 GAP 及阶段。 |

## 2. 按阶段拆分

| 阶段 | Python 生产执行器保留 | 迁出或复用现有能力 | 代码切分点 |
|---|---|---|---|
| P1 证据补全和身份映射 | 对已授权快照排序、分批、上下文裁剪、短编号映射、转述与原话区分。报告送模覆盖和截断原因。 | DATA 维护来源键、原件及修订。Knowledge 按员工、账号、日期和对象补历史、去重、做身份匹配与全量覆盖审计。COS 确认账号对应的商机联系人。 | [workroom_memory.py](../src/lead_agent/agents/ppvvcc/nodes/memory.py) 的 prepare 是本地文件入口，merge 和 resolve 拆开。Python 保留 [cos_workroom.py](../src/lead_agent/agents/ppvvcc/schemas.py) 的 alias_payload、references 以及快照内校验。 |
| P2 角色与评分 | trust、signals、infer_roles、dual 以及 timeline、grade、score。根据角色和行为给出分档、候选分、缺证原因与引用。 | COS 管理角色核实、量表发布版本、正式分和人工修正。Knowledge 验证活动归属、版本与可见性。 | [workroom_verification.py](../src/lead_agent/agents/ppvvcc/nodes/verification.py)、[workroom_rules.py](../src/lead_agent/agents/ppvvcc/rules.py)、[cos_scale.py](../src/lead_agent/agents/ppvvcc/scale.py)。保留一套定档计算，避免 Go 再写一套关键词评分。 |
| P3 角色档案 | 根据经授权的历史角色摘要评估是否适用于本轮，输出角色建议、原文和冲突点。 | COS 持有联系人档案、有效期、确认、驳回、撤销及变更审计。跨项目仅传有权限的候选提示，同客户不等于同项目授权。 | [role_profiles.py](../src/lead_agent/agents/ppvvcc/role_profiles.py) 中 proposed 可保留提案生成，reuse 只消费摘要。heads、snapshot、append、observe、before_resume、管理接口交给 COS 或本地模拟适配器。 |
| P4 历史评分与跨周期跟踪 | 判断旧依据是否仍支持评分，关联历史 GAP 候选，生成计划建议，分别判断任务条件和 GAP 条件。 | Knowledge 计算新增、更正、移出清单。COS 维护已确认基线、GAP ID、主次、计划版本及下发。ATL 持有任务号、反馈、验收。 | [workroom_cycles.py](../src/lead_agent/agents/ppvvcc/nodes/cycles.py) 保留 inherit 的证据判断、same_gap 的候选匹配、evaluate、revalidate。拆出 prepare、check、persist、commit_gaps、tracking、resume_gap 的正式读写和流转逻辑。 |
| P5 主攻核实、评分补强、消息触发 | 识别角色不确定、缺失和冲突，提示补什么材料。保留 observed_issue、operational_need 及复检推理。 | COS 认定主攻关系并管理生效日期。DATA 接收来源变更，Knowledge 持久化消费进度、合并短时间增量、按受影响商机触发。Python 仅对分析请求去重。 | [yunke_review.py](../src/lead_agent/agents/ppvvcc/adapters/yunke.py) 的 receive、merge、Inbox.poll 保留为本地回放工具。生产不再由 Python 扫描云客目录。 |

### 评分与角色的三个例外

- 当前 dual 中的 verified 是满足现有证据规则的建议分。只有 COS 保存过确认人、依据和版本的记录才能作为正式历史分。建议分、待核实分、已确认分分栏展示，不相加。C1 依赖已有控制判断，缺依据时保留空值。
- 当前 Contact.verified 默认为 True，方便兼容旧表单。生产接口应由 Go 根据有效关系构建快照，未知默认待核实，禁止浏览器直接指定可信角色。角色撤销后重新核权，不从旧检查点恢复授权。
- Python 可建议“沿用上轮分数”“与 GAP-01 相似”。是否采用要由 COS 在当前版本上判断。不能只凭标题覆盖旧 GAP，也不能因新消息里没提旧问题就自动关闭。

## 3. 现有 33 个图节点逐项处理

下表中的“迁出”指迁出业务决定与正式写入。原节点可以继续在本地调试图模拟，生产图以接收业务事件或返回分析结果替代。

| 节点名称 | 建议 | 生产形态 |
|---|---|---|
| snapshot、merge_history、collect_history | 拆分 | Go 生成授权快照及增量，Python 校验快照、合并上下文窗口，不能从本地档案绕开权限。 |
| resolve_primary、identity、profile_reuse | 拆分 | Go 提供正式映射和生效期。Python 识别冲突、解释无法使用的原因。 |
| verify_primary、role_review | 迁出业务决定 | COS 界面核实，服务端记录操作者与理由，返回新关系版本。图只等待并复算。 |
| coverage、compare | 拆分 | Knowledge 对全量来源负责。Python 报告本轮可分析性、输入指纹和失效依赖。 |
| extract_events、timeline、trust、infer_roles | 保留 | 事实抽取、时序纠错、可信度和角色推断，不改正式档案。 |
| score、inherit、dual | 保留分析 | 输出分档、引用、沿用建议及待核实分。已确认分由 COS 管理。 |
| assess、validate、reconcile | 拆分 | Python 输出阻碍、计划、匹配建议并做结构校验。Go 二次校验原文和版本，分配正式 ID。 |
| revalidate、task_check、gap_check | 保留分析 | 分别返回任务交付、差距消除的结论、引用和缺项。task_check 不再直接写业务任务状态。 |
| confirm、select、plan_edit | 迁出 | COS 保留分析草稿、人工确认、选择主 GAP、修订计划与版本冲突处理。 |
| dispatch、feedback_form、evidence_form | 迁出 | COS 投递，ATL 接单与反馈，DATA 或 Knowledge 提供获准使用的成果证据。 |
| task_confirm、gap_close | 迁出 | ATL 验收任务，COS 独立关 GAP，阶段推进另行判断。 |
| recheck、finish | 保留执行控制 | 用新授权输入复算，返回分析提案、缺证项及运行结果。finish 只结束执行。 |

## 4. 不能只改图节点的原因

| 当前入口 | 现有行为 | 改造建议 |
|---|---|---|
| [agent_debug.py](../src/lead_agent/agent_debug.py) 的 enqueue、resume | 入队时加载本地角色与周期，恢复时检查版本并处理角色写入。 | 保留调试接口。独立生产入口接收 Go 签发的快照、版本和审核回执，不让调用方提交裸分数或直接覆盖历史。 |
| [flow_jobs.py](../src/lead_agent/flow_jobs.py) 的 process_one 内部 persist | 图暂停或完成时会调用周期持久化逻辑。等待人工时还会记录角色建议。 | 生产 Worker 只落执行状态、检查点、回执和必要的审计信息。本地角色与周期写入由调试适配器处理。 |
| [schema.py](../src/lead_agent/schema.py) 的 pp_role_event | 混合候选与正式角色事件。 | 正式档案归 COS，候选作为提案关联。保留原表作回放，不将试验确认批量转入正式库。 |
| pp_cycle_event | 按确认后的暂停点和结束点追加记录，含原文、评分、GAP、计划和任务。 | 依据类型拆到 Knowledge、COS 和 ATL。同一次分析可能有多条事件，迁移核对按分析号和业务版本去重。 |
| pp_yunke_head | 每租户、商机的未确认消息和接收版本。 | 归 Knowledge 增量调度。切换时先核对未处理批次，避免两个消费者重复触发。 |
| studio_job、studio_step、LangGraph 检查点 | 运行队列、调试轨迹、暂停与恢复。 | 执行能力留 Python，生产与调试按环境隔离。限制原文、Prompt 和模型回执的访问与留存。 |

**两个动作名称容易引起误解。** Python 的 dispatch 只在本地生成任务字典。Go 的 workroomPlanCommand 当前也会把任务追加到作战室 doc.Tasks。两条路径均不能作为 ATL 已接单的证明。切换后正式任务号应来自 ATL，COS 只保存业务关联、待发事件和回执。另一个差异是当前 Go 通过 GAP ID 查找并修订一条计划，V4 案例却有预约和取得确认两项动作。建议评审时明确采用一个计划版本下的多个行动项，避免第二项覆盖第一项。

## 5. 建议的生产接口与迁移顺序

**现有对接差异。** Go 的 `projects/cos-v2-server/internal/core/workroom_inference.go` 由 runWorkroomInference 同步发送 agent_id、operation、input，并校验返回内容。Python 现有入口是 `/api/debug-agents/{code}/runs`。V4 中的 `POST /runs`、`GET /runs/{id}` 是拟议异步契约，需新增适配。当前 Go 对该推理请求限制 100 条证据，Python 本地调试可从档案补入更多记录，须约定快照引用、窗口与超限处理，不能静默截断。

1. **先分离调试和生产。** 保留现有工作台和 33 节点完整回放。生产复用分析函数，按 ppvvcc、task_review、gap_review 暴露能力。Go 提供请求号、商机和阶段版本、已授权快照、量表版本、有效角色及必要历史摘要。Python 返回运行号、引用、分数建议、缺证项、GAP 和计划草稿、复检结论、模型与代码版本。
2. **先接通只读分析。** 复用 Go 的 `opportunity_workroom_command_ai.go` 中 workroomPrepareInference、workroomInferenceContext 和 `workroom_inference.go` 中 validateWorkroomInference。保留原请求号和输出核验，增加异步查询与超时恢复。先并行对比分析结果，不创建任务。
3. **切换业务写入。** 在 `opportunity_workroom_state.go` 复用 workroomApply、workroomConfirmAnalysis、workroomGapCommand、workroomPlanCommand，补齐角色和跨周期版本校验。先在 COS 写入待审草稿，再由获授权的人确认。每类状态同时只能有一个正式写入方。
4. **接入 ATL 与增量触发。** 行动项按租户、计划、版本、行动项编号幂等投递。ATL 返回执行和验收结果。Knowledge 负责新证据去重和调度。若同一等待节点的前提仍有效，可以 Command 恢复。若阶段、角色或计划已换版，先重算受影响部分，必要时新建运行并关联前序。不要同时启动两条复检路径。
5. **回归与切换。** 用 [P5 的 7 笔回放](PPVVCC-P5主攻核实与自动复检-20261216.md) 比对相同输入下的引用、已核实建议、待核实建议和缺证原因。另测撤权、重复投递、旧计划回执、模型超时、任务通过但 GAP 不通过。按租户切换，保留只读追溯。回退时停止新入口，按原请求号对账，不能重发已接单任务。

## 6. 温控试点走一遍

张三选了 11 条沟通，Knowledge 冻结 v3。Python 识别陈工愿意引荐、周总还没表态，给出 P2 建议和取得本人确认的行动草稿。销售确认后，COS 保存正式 GAP 和计划版本。ATL 接收行动项，预约成功只证明约到了人。

两天后新增 E12。Knowledge 核实周总身份和消息归属，生成 v4。Python 分别核对任务交付条件与 GAP 目标，返回周总已确认两栋、28℃ 上限和验收日期的依据。ATL 核对任务成果，销售在 COS 确认关闭对应 GAP。预算审批仍需独立凭据。若 E12 只是转述，Python 返回缺证原因，业务状态保持开放。

V4 图中第 07 步是该模拟案例的模型调用点。现有代码还会分批提取事实，满足条件时调用计划生成、任务复检和 GAP 复检。性能评估应统计每次运行的实际调用，不能按每笔商机固定一次估算。

