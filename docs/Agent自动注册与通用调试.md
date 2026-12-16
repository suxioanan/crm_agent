# 添加一个只写 Python 的调试 Agent

工作台在 [http://127.0.0.1:8000](http://127.0.0.1:8000) 的「LangGraph 调试」页展示可调试的 Agent。企业线索图和历史 PPVVCC V1 保留原有业务页面。PPVVCC V2 使用通用调试器，附带量表与业务结果展示。新增 Agent 默认使用通用调试器，不需要修改页面、路由、任务队列或调试列表。

## 先试一次报价复核

打开「报价复核 Agent」，默认输入两台温控器，每台 3600 元。选重点客户并开始调试，合计 7200 元后暂停。填写审核意见并提交，原线程从中断恢复。切到「节点数据」查看实际输入和输出增量，切到「状态」查看检查点，切到「源码」查看节点函数及构图代码。点击执行记录可回放。把客户等级改为普通再新建一轮，低于一万元会直出常规草稿。无真实报价下发。报价复核 V2 在模型启用时调用模型生成复核建议，金额和审批分流仍按代码规则执行。

## 新建文件

在 `src/lead_agent/agents/` 新建 `text_length.py`，或者创建带 `__init__.py` 的子包。使用能被 Python 导入的模块名。下方示例可独立运行。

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
| [quote_review.py](../src/lead_agent/agents/quote_review.py) | 嵌套对象数组、枚举、条件边、人工审核、恢复的完整示例。 |

## 使用配置的模型

有模型调用的插件在类中声明 `uses_model = True`。将节点定义为实例方法，在节点执行期间通过 `self.model.generate_structured(system_prompt=..., user_prompt=..., response_model=...)` 使用 Worker 注入的模型。不要将模型对象或密钥写入状态。构图阶段和关闭模型时 `self.model` 为 None。参考报价复核的 summarize 方法。已提交的任务会核对 Worker 模型名称，旧版本记录可查看，版本不匹配的中断请新建调试。

## 交互与可观测性

- 表单支持文本、整数、小数、布尔、枚举、对象、数组和常用可选字段。复杂联合类型和自由结构可用 JSON 编辑器。Pydantic 最终校验输入。单次输入及恢复答复限制 128 KB。
- 使用 `interrupt("请复核", response_schema=Decision)` 声明人工中断。Decision 为 Pydantic 模型，工作台根据 Schema 生成答复表单。未提供 Schema 时默认输入文本。恢复会重新进入中断所在节点，将副作用放在中断之后并设计幂等键。
- 让图的路由提供明确的路径映射，方便展示条件分支。通用画布展示顶层图，按层自动排版。回放读取已保存的节点记录，不重新执行。异步专用节点、子图内部逐层展开和自定义控件不在当前通用协议内。
- Prompt 页依赖 LangChain 聊天模型回调。绕过 LangChain 直接请求模型或未传播回调时不会自动采集。新记录保存聊天消息和模型回复正文，旧记录可能只保留前 8000 字符。模型未上报用量时不推算 Token。
- `studio_job` 保存图定义快照、输入、暂停信息和输出，`studio_step` 按序记录节点数据。历史按租户和编码过滤，保留原始图及源码快照。代码、图定义或输入输出结构的指纹变化后，旧记录可读，旧中断不能用新版本强行恢复。依赖其他模块的改动应主动增加 version。需兼容旧任务时，保留旧模块并用新编码发布。
- 插件是受信任的本地 Python 代码，具有 Worker 的权限。不要放入不可信脚本。调试数据、Prompt、节点源码会保存到本地业务库。密钥从服务端环境读取，不要写入节点源码、State 或表单。自定义外部调用需要自行配置授权、超时、调用限额与幂等策略。

## 验证命令

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_registered_agents.py -q
```

自动化测试覆盖临时模块发现、重复编码、离线 LangChain 回调、图分支、租户隔离、版本校验、重复提交、人工中断和跨实例恢复。
