# 添加一个只写 Python 的调试 Agent

工作台在 [http://127.0.0.1:8000](http://127.0.0.1:8000) 的「LangGraph 调试」页展示可调试的 Agent。企业线索图和历史 PPVVCC V1 保留原有业务页面。PPVVCC V2 使用通用调试器，附带量表与业务结果展示。新增 Agent 默认使用通用调试器，不需要修改页面、路由、任务队列或调试列表。

## 业务包和代码入口

每个业务包在 `src/lead_agent/agents/` 下独立维护。调试列表有 5 个入口，历史记录另保留 V1 兼容入口。

| 业务包 | 入口 | 流程定义 | 维护范围 |
|---|---|---|---|
| customer_demand | [注册](../src/lead_agent/agents/customer_demand/agent.py) | [需求分析图](../src/lead_agent/agents/customer_demand/graph.py) | 提取需求、核对证据、生成跟进建议与人工复核，详见[浏览器实测](客户需求分析Agent-浏览器实测-20261217.md) |
| ppvvcc | [注册及恢复校验](../src/lead_agent/agents/ppvvcc/agent.py) | [共享图](../src/lead_agent/agents/ppvvcc/graph.py) | 33 节点工作台及正式推理共用的业务逻辑 |
| ppvvcc_replay | [注册](../src/lead_agent/agents/ppvvcc_replay/agent.py) | [快照图](../src/lead_agent/agents/ppvvcc_replay/graph.py) | 单次请求、样例与结果契约，直接使用 PPVVCC 正式适配器 |
| quote_review | [注册](../src/lead_agent/agents/quote_review/agent.py) | [报价图](../src/lead_agent/agents/quote_review/graph.py) | 适合参考的简短示例，含条件边、模型调用与人工复核 |
| lead_discovery | [内置注册](../src/lead_agent/agents/lead_discovery/agent.py) | [线索发现图](../src/lead_agent/agents/lead_discovery/graph.py) | 保留专用任务队列、CRM 审核和 Studio 入口 |
| ppvvcc_v1 | [历史运行接口](../src/lead_agent/agents/ppvvcc_v1/agent.py) | [旧版图](../src/lead_agent/agents/ppvvcc_v1/graph.py) | 保留旧记录及原有恢复路径，默认禁止新建 |

### 对照工作台查看 PPVVCC 的 33 个节点

1. 从 `ppvvcc/agent.py` 的 `WorkroomAgent.build_graph()` 进入。
2. [graph.py](../src/lead_agent/agents/ppvvcc/graph.py) 注册 15 个共享分析节点与 2 个复检节点。[state.py](../src/lead_agent/agents/ppvvcc/state.py) 定义共享状态。
3. [adapters/mock.py](../src/lead_agent/agents/ppvvcc/adapters/mock.py) 的 `nodes()` 组装 33 个节点，`connect()` 负责工作台顺序边和条件边。业务节点函数位于 [nodes](../src/lead_agent/agents/ppvvcc/nodes/)。
4. [adapters/production.py](../src/lead_agent/agents/ppvvcc/adapters/production.py) 接收上游快照，复用共享推理图。修改共享节点后，同时验证调试和正式调用。

### 新业务怎么分工

每位开发者维护自己的包及对应测试。用唯一的 `code` 和 `@register_agent` 声明一个入口即可。API、Worker、注册扫描、模型客户端、数据库迁移和通用表单位于业务包外，集中维护。原来根目录下的同名模块仅兼容旧导入，新增逻辑请写入业务包。

```text
agents/customer_demand/
  __init__.py
  agent.py       注册、输入输出、build_graph 入口
  graph.py       节点、顺序边和条件路由
  state.py       中间状态
  schemas.py     输入、输出及人工交互 DTO
  prompts.py     模型提示词
  rules.py       业务规则
  nodes/         节点实现，含 __init__.py
  adapters/      按需区分本地调试和正式数据来源
```

可从下方单文件示例开始，按业务复杂程度拆分。拆分后在类中声明 `graph_source = staticmethod(graph.build_graph)` 以展示实际构图代码，使用 `revision_modules = (graph, state, schemas, prompts, rules, ...)` 收录所有影响执行结果的依赖模块，包括具体节点文件。上式省略号表示继续列出模块。新增 JSON 样例资源需在 pyproject.toml 中声明 package-data 并验证 wheel。

自动注册仅适用于通用调试接口。正式接入需单独定义调用契约、授权与业务边界。升级时重启 API 与所有 Worker。此次拆包对迁移前已验证的 3 个调试版本保留原指纹，其他源码变更仍按版本检查。

## 先试一次报价复核

打开「报价复核 Agent」，默认输入两台温控器，每台 3600 元。选重点客户并开始调试，合计 7200 元后暂停。填写审核意见并提交，原线程从中断恢复。切到「节点数据」查看实际输入和输出增量，切到「状态」查看检查点，切到「源码」查看节点函数及构图代码。点击执行记录可回放。把客户等级改为普通再新建一轮，低于一万元会直出常规草稿。无真实报价下发。报价复核 V2 在模型启用时调用模型生成复核建议，金额和审批分流仍按代码规则执行。

## 新建文件

在 `src/lead_agent/agents/text_length/` 新建空的 `__init__.py` 和 `agent.py`，把以下代码写入 `agent.py`。使用能被 Python 导入的模块名。下方示例可独立运行。

```python
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from lead_agent.agent_registry import BaseAgent, register_agent


class Input(BaseModel):
    text: str = Field(title="客户原话", min_length=1)


class Output(BaseModel):
    length: int


class State(TypedDict, total=False):
    text: str
    length: int


def measure(state: State):
    """统计去掉首尾空白后的字符数。"""
    return {"length": len(state["text"].strip())}


@register_agent(
    code="text_length",
    name="客户原话统计",
    version=1,
    category="消息处理",
    description="输入一条客户原话，输出字符数。",
    input_schema=Input,
    output_schema=Output,
    sample={"text": "确认先试点两栋"},
)
class TextLengthAgent(BaseAgent):
    def build_graph(self):
        graph = StateGraph(State)
        graph.add_node("measure", measure, metadata={"title": "统计字符数"})
        graph.add_edge(START, "measure")
        graph.add_edge("measure", END)
        return graph
```

在项目根目录运行以下命令可先检查扫描结果。

```powershell
.\.venv\Scripts\python.exe -c "from lead_agent.agent_registry import discover; print(list(discover()))"
```

保存后重启 FastAPI 和所有 Worker，再刷新调试列表。Python 源码由启动进程加载，前端无需重新打包。首次安装或从旧环境升级请先按 [启动说明](../启动说明.txt) 更新依赖。本次复用 0006 表结构。

## 对照 Java 理解接口

| Python 入口 | 用途 |
| --- | --- |
| [register_agent 和 discover](../src/lead_agent/agent_registry.py) | 类似注解加包扫描。编码只允许小写字母开头、后接小写字母、数字或下划线，最长 48 位。重复、保留编码、构图错误或无效样例会导致启动失败。 |
| BaseAgent.build_graph | 类似工厂方法。无参实例化，返回同步 StateGraph。由框架统一编译并绑定持久化检查点。不要在导入、构造或构图时调用模型、写数据库或发起业务操作。 |
| input_schema 和 output_schema | 使用 Pydantic 声明请求和响应。输入校验后按 Python 字段名传入字典状态。输出模型选取最终状态中的同名字段，省略时展示最终状态。状态和前端数据应可 JSON 序列化。 |
| [agent_debug.py](../src/lead_agent/agent_debug.py) | 同一组通用 API 与 Worker 执行代码。用运行 ID 作为 thread_id，通过任务事件与检查点采集运行数据。 |
| [报价复核入口](../src/lead_agent/agents/quote_review/agent.py) | 嵌套对象数组、枚举、条件边、人工审核、恢复的完整示例。 |

## 使用配置的模型

有模型调用的插件在类中声明 `uses_model = True`。将节点定义为实例方法，在节点执行期间通过 `self.model.generate_structured(system_prompt=..., user_prompt=..., response_model=...)` 使用 Worker 注入的模型。不要将模型对象或密钥写入状态。构图阶段和关闭模型时 `self.model` 为 None。参考报价复核的 summarize 方法。已提交的任务会核对 Worker 模型名称，旧版本记录可查看，版本不匹配的中断请新建调试。

## 交互与可观测性

- 表单支持文本、整数、小数、布尔、枚举、对象、数组和常用可选字段。复杂联合类型和自由结构可用 JSON 编辑器。Pydantic 最终校验输入。单次输入及恢复答复限制 128 KB。
- 使用 `interrupt("请复核", response_schema=Decision)` 声明人工中断。Decision 为 Pydantic 模型，工作台根据 Schema 生成答复表单。未提供 Schema 时默认输入文本。恢复会重新进入中断所在节点，将副作用放在中断之后并设计幂等键。
- 让图的路由提供明确的路径映射，方便展示条件分支。通用画布展示顶层图，按层自动排版。回放读取已保存的节点记录，不重新执行。异步专用节点、子图内部逐层展开和自定义控件不在当前通用协议内。
- Prompt 页依赖 LangChain 聊天模型回调。绕过 LangChain 直接请求模型或未传播回调时不会自动采集。新记录保存聊天消息和模型回复正文，旧记录可能只保留前 8000 字符。模型未上报用量时不推算 Token。
- `studio_job` 保存图定义快照、输入、暂停信息和输出，`studio_step` 按序记录节点数据。历史按租户和编码过滤，保留原始图及源码快照。代码、图定义或输入输出结构的指纹变化后，旧记录可读，旧中断不能用新版本强行恢复。依赖其他模块的改动应主动增加 version。需兼容旧任务时，保留旧模块并用新编码发布。
- 插件是受信任的本地 Python 代码，具有 Worker 的权限。不要放入不可信脚本。调试数据、Prompt、节点源码会保存到本地业务库。密钥从服务端环境读取，不要写入节点源码、State 或表单。自定义外部调用需要自行配置授权、超时、调用限额与幂等策略。

## 用 Python 定义调试表单

新建运行使用注册时的 `input_schema`，人工补证使用 `interrupt` 的 `response_schema`。两个入口均由 SchemaForm 读取 Pydantic JSON Schema。推荐直接声明类型，字段名和中文标题可按业务命名。

```python
from datetime import date, time
from typing import Literal
from pydantic import AwareDatetime, BaseModel, Field
from langgraph.types import interrupt

class FollowUp(BaseModel):
    occurred_at: AwareDatetime = Field(title="沟通时间")
    next_day: date | None = Field(None, title="回访日期")
    next_time: time | None = Field(None, title="回访时间")
    channel: Literal["wechat", "phone"] = Field(
        title="来源",
        json_schema_extra={"x-enum-labels": {"wechat": "微信", "phone": "电话"}},
    )
    quote: str = Field(
        title="客户原话", min_length=1, max_length=2000,
        json_schema_extra={"x-widget": "textarea", "x-rows": 4, "x-placeholder": "逐字填写客户答复"},
    )

def collect(state):
    reply = interrupt("补充客户沟通", response_schema=FollowUp)
    return {"feedback": FollowUp.model_validate(reply).model_dump(mode="json")}
```

| Python 或 Schema | 表单表现 |
|---|---|
| `date`、`time`、`datetime` / `AwareDatetime` | 原生日期、时间、日期时间选择器。可点今天或当前时间 |
| 需要保留字符串类型的日期时间 | 在 Field 中指定 `json_schema_extra={"format":"date-time"}`，纯日期或时间用 `date`、`time` |
| `Literal` 或枚举 | 下拉选项。可用 x-enum-labels 映射中文，提交值仍是原始值 |
| 整数、小数 | 读取上下限、整数开区间和适用的 multipleOf 步长。精确限制仍由 Python 校验 |
| `format` 为 email、uri、uuid | 邮箱、网址或 UUID 输入框 |
| 字符串 | maxLength 至少 500 时默认多行，可用 x-widget 指定 text 或 textarea。x-placeholder 或 examples 首项用作占位提示 |
| 嵌套模型和列表 | 递归生成子表单。复杂联合类型使用 JSON 编辑器 |

新选的日期时间按浏览器本地时区生成偏移，例如上海时间 09:00 会提交为 `2026-12-17T09:00:00+08:00`。已有时间按原偏移显示和编辑，点击“当前时间”改用浏览器本地时间。未编辑的原值保留微秒。纯日期、纯时间不自动添加时区。只接受无时区日期时间时，可配合 NaiveDatetime 声明 `json_schema_extra={"x-timezone":"naive"}`。

`x-widget: hidden` 仅用于有默认值的内部字段。JSON 编辑、请求和运行记录仍可能显示这些字段，权限与业务校验必须在服务端执行。

在 frontend 目录运行 `node --test src/schemaFields.test.js` 验证控件匹配和时间转换。

### 人工交互表单的联动

以下扩展可通过 Python 的 `json_schema_extra` 或中断节点返回的 JSON Schema 声明。参见 [角色复核](../src/lead_agent/agents/ppvvcc/nodes/contacts.py)、[执行反馈](../src/lead_agent/agents/ppvvcc/nodes/planning.py) 和 [证据表单](../src/lead_agent/agents/ppvvcc/nodes/evidence.py)。

| 扩展 | 用法 |
|---|---|
| x-explicit | 枚举设为 true 时不默认选择第一项。用于审批、反馈、派单等需要明确决定的字段 |
| x-advanced | 折叠低频字段。必填且没有默认值的字段请保持可见 |
| x-show-if | 如 `{"choice":["未完成","暂缓"]}`，仅当同级字段取对应值时显示。结合 x-required-visible 标记显示时必填，服务端也要验证 |
| x-fill | 以当前选项为键，填入同级字段。切换对象时清空上一对象的判断和理由 |
| x-options | 用 field 指向同级选择字段，values 将其不同取值映射为允许显示的枚举项 |
| x-presets | 对象级候选列表，每项含 label、values。显式选择后批量填入。x-clear-on-edit 可以在手改姓名时清除关联编号及角色 |
| x-preserve | 数组级配置，key 是记录编号字段，fields 是摘要字段。默认列表中已提交的项目显示为可移除的只读摘要 |

表单联动只影响交互。恢复时仍需用 validate_reply 校验证据、权限和必要的业务条件。不要从姓名推测身份，不要把执行说明当作客户原话。

## 验证命令

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_registered_agents.py -q
```

自动化测试覆盖临时模块发现、重复编码、离线 LangChain 回调、图分支、租户隔离、版本校验、重复提交、人工中断和跨实例恢复。


## 如何给条件虚线标注业务条件

在 Agent 包的 `__init__.py` 中声明起点、终点与文案。下面的键是节点 ID，例如 `generate_advice`，与路由返回值 `advice` 有区别。

```python
BRANCH_LABELS = {
    "check_demand": {"generate_advice": "有需求", "ignore": "无需求"},
    "human_review": {"finish": "确认", "reject": "驳回"},
}
```

也可以在 Python 构图时给起点的 `metadata` 添加 `"branch_labels": {"generate_advice": "有需求", "ignore": "无需求"}`，保留已有的 title 和 order。节点配置优先于包配置。两处均未配置时，取 LangGraph 返回的边标签，缺失时取目标节点名称。建议用简短文案，避免密集分支互相遮挡。

实际分支仍由 `add_conditional_edges` 决定。重启 API 和 Worker，刷新工作台。未经过的条件显示紫色虚线，经过后变成绿色实线并保留条件文字。只调整包级文案不影响现有调试任务的执行指纹。
