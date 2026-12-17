"""通用工作流定义、变量校验及 LangGraph 编译器。节点只执行服务端注册的处理器。"""

import json
import math
import os
import re
import time
from time import perf_counter
from typing import Literal, TypedDict
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field

from lead_agent.agents.lead_discovery.workflows import Flow
from lead_agent.flow_extensions import install as install_extensions
from lead_agent.flow_extensions import model_call
from lead_agent.llm import ModelProviderError
from lead_agent.service import GRAPH_REGISTRY

REF = re.compile(r"\$\{([^{}]+)\}")
KEY = r"^[a-z][a-z0-9_]{0,39}$"


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(pattern=KEY)
    kind: str
    title: str = Field(max_length=80)
    x: float = Field(ge=-50000, le=50000)
    y: float = Field(ge=-50000, le=50000)
    config: dict[str, str] = Field(default_factory=dict)
    retries: int = Field(default=0, ge=0, le=3)
    on_error: Literal["stop", "fallback"] = "stop"
    fallback: str = Field(default="", max_length=4000)
    model_ref: str = Field(default="", max_length=64)
    prompt_ref: str = Field(default="", max_length=64)


class Edge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    target: str
    port: Literal["next", "yes", "no"] = "next"


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=100)
    nodes: list[Node] = Field(min_length=1, max_length=40)
    edges: list[Edge] = Field(max_length=80)


class Answer(BaseModel):
    answer: str


class State(TypedDict, total=False):
    inputs: dict
    outputs: dict
    route: str
    result: dict


# 元数据同时生成前端配置表单和服务端校验规则。选项为空表示可输入模板。
REGISTRY = {}


def register(kind, title, outputs, fields=None):
    def bind(fn):
        REGISTRY[kind] = dict(title=title, outputs=outputs, fields=fields or {}, fn=fn)
        return fn

    return bind


def catalog():
    return {
        k: {key: v for key, v in spec.items() if key != "fn"}
        for k, spec in REGISTRY.items()
    }


def endpoints():
    key = "STUDIO_HTTP_ENDPOINTS"
    raw = os.getenv(
        key, dotenv_values(".env.local", interpolate=False).get(key) or "{}"
    )
    urls = json.loads(raw)
    if not isinstance(urls, dict):
        raise ValueError("STUDIO_HTTP_ENDPOINTS 须为 JSON 对象")
    return {
        k: v
        for k, v in urls.items()
        if isinstance(v, str)
        and urlsplit(v).scheme in ("http", "https")
        and urlsplit(v).hostname
        and not urlsplit(v).username
    }


def stringify(value):
    return (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, allow_nan=False)
    )


@register("START", "开始", [], {"inputs": ["输入变量（英文名，逗号分隔）", "message"]})
def start(c, ctx):
    return ctx["inputs"]


@register("END", "结束", ["result"], {"result": ["返回结果", ""]})
def finish(c, ctx):
    return {"result": c["result"]}


@register(
    "TOOL",
    "工具调用",
    ["value"],
    {
        "tool": ["工具", "trim", ["trim", "length", "uppercase", "json_field"]],
        "text": ["数据", ""],
        "key": ["字段名（仅取字段时填写）", ""],
    },
)
def tool(c, ctx):
    value = c["text"]
    if c["tool"] == "json_field":
        obj = json.loads(value) if isinstance(value, str) else value
        if not isinstance(obj, dict) or c["key"] not in obj:
            raise ValueError("未找到指定 JSON 字段")
        value = obj[c["key"]]
    elif c["tool"] == "length":
        value = len(value)
    elif c["tool"] == "uppercase":
        value = stringify(value).upper()
    else:
        value = stringify(value).strip()
    return {"value": value}


@register(
    "CONDITION",
    "条件分支",
    ["matched"],
    {
        "left": ["判断值", ""],
        "op": ["比较方式", "contains", ["contains", "eq", "gte", "gt", "lt"]],
        "right": ["比较值", "采购"],
    },
)
def condition(c, ctx):
    a, b = c["left"], c["right"]
    op = c["op"]
    if op == "contains":
        matched = stringify(b) in stringify(a)
    elif op == "eq":
        matched = stringify(a) == stringify(b)
    else:
        a, b = float(a), float(b)
        if not math.isfinite(a) or not math.isfinite(b):
            raise ValueError("比较值必须是有限数字")
        matched = {"gt": a > b, "lt": a < b, "gte": a >= b}[op]
    return {"matched": matched}


@register(
    "APPROVAL",
    "人工审批",
    ["approved", "comment"],
    {"question": ["审批说明", "是否同意继续？"]},
)
def approval(c, ctx):
    return interrupt({"node": ctx["node"], "question": stringify(c["question"])})


@register(
    "AI",
    "大模型",
    ["answer", "mode"],
    {
        "system": ["系统提示词", "请提取采购需求，并保留证据。"],
        "prompt": ["用户提示词", ""],
        "sample": ["离线模拟回答", "模拟结果：客户有采购意向，需人工核实。"],
    },
)
def ai(c, ctx):
    if not ctx["external"]:
        return {"answer": stringify(c["sample"]), "mode": "模拟"}
    return model_call(c, ctx, Answer)


@register("AGENT", "Agent", [], {"agent_id": ["选择 Agent", ""]})
def agent(c, ctx):
    """只允许按服务端登记的调用契约分派，名称、参数和输出由对应适配器定义。"""
    code = c["agent_id"]
    return AGENT_ADAPTERS[code]["invoke"](GRAPH_REGISTRY[code], c, ctx)


def invoke_discovery(factory, c, ctx):
    # 复用企业线索发现的校验、检索、抽取、匹配与评分，不生成业务审核项。
    industries = [
        x.strip() for x in re.split("[、,，]", stringify(c["industry"])) if x.strip()
    ]
    binding = ctx.get("bindings", {}).get(c["agent_id"])
    workflow = Flow.model_validate(binding["flow"]) if binding else None
    child = factory(None, None, analysis_only=True, workflow=workflow)
    result = child.invoke(
        {
            "target_profile": {"industry": industries},
            "task_id": ctx["job"],
            "tenant_id": ctx["tenant"],
            "status": "RUNNING",
        }
    )
    companies = result["scored_candidates"]
    return {"companies": companies, "count": len(companies)}


# 图注册决定可执行入口，适配器负责当前 Agent 特有的输入映射和输出契约。
AGENT_ADAPTERS = {
    "lead_discovery": dict(
        fields={"industry": ["目标行业（逗号分隔）", "制造业,物流"]},
        outputs=["companies", "count"],
        description="使用内置样本，按入队时已发布的线索流程检索、匹配、评分和筛选。返回企业列表与数量，不写入 CRM。",
        invoke=invoke_discovery,
    )
}


def agent_options(db):
    return {
        row["agent_code"]: dict(
            title=row["title"],
            **{
                k: v
                for k, v in AGENT_ADAPTERS[row["agent_code"]].items()
                if k != "invoke"
            },
        )
        for row in db.execute("SELECT agent_code,title FROM agent_definition")
        if row["agent_code"] in AGENT_ADAPTERS and row["agent_code"] in GRAPH_REGISTRY
    }


def schema_for(n):
    spec = REGISTRY[n.kind]
    if n.kind != "AGENT":
        return spec
    code = n.config.get("agent_id")
    if not code or code not in AGENT_ADAPTERS or code not in GRAPH_REGISTRY:
        raise ValueError(f"{n.title} 请先选择可用的 Agent")
    adapter = AGENT_ADAPTERS[code]
    return dict(
        fields={**spec["fields"], **adapter["fields"]}, outputs=adapter["outputs"]
    )


def restore_definition(raw):
    """早期草稿只存有 industry，旧定义读取时保留当时的企业线索语义。"""
    for n in raw["nodes"]:
        if n["kind"] == "AGENT" and set(n["config"]) == {"industry"}:
            n["config"]["agent_id"] = "lead_discovery"
    return raw


@register(
    "HTTP",
    "HTTP 请求",
    ["data", "status"],
    {
        "endpoint": ["GET 接口别名", "demo"],
        "query": ["查询参数 q", ""],
        "sample": ["离线响应 JSON", '{"message":"采购20台设备"}'],
    },
)
def http(c, ctx):
    if not ctx["external"]:
        return {"status": 200, "data": json.loads(c["sample"])}
    url = endpoints().get(c["endpoint"])
    if not url:
        raise ValueError("请在服务端配置对应的 HTTP 接口别名")
    with httpx.stream(
        "GET",
        url,
        params={"q": stringify(c["query"])},
        timeout=10,
        follow_redirects=False,
        trust_env=False,
    ) as resp:
        resp.raise_for_status()
        buf = bytearray()
        for chunk in resp.iter_bytes(16384):
            buf.extend(chunk)
            if len(buf) > 65536:
                raise ValueError("接口响应超过 64 KB")
        return {"status": resp.status_code, "data": json.loads(buf)}


install_extensions(register)


def inputs(node):
    return [
        k.strip()
        for k in re.split("[,，、]", node.config.get("inputs", ""))
        if k.strip()
    ]


def structure(flow):
    nodes = {n.id: n for n in flow.nodes}
    if len(nodes) != len(flow.nodes) or any(
        n.kind not in REGISTRY
        or n.id in ("constructor", "prototype", "inputs", "outputs", "route", "result")
        for n in flow.nodes
    ):
        raise ValueError("节点类型未知、ID 重复或保留")
    if len(flow.model_dump_json().encode()) > 262144:
        raise ValueError("流程定义超过 256 KB")
    if sum(n.kind == "START" for n in flow.nodes) != 1:
        raise ValueError("草稿须保留一个开始节点")
    out = {key: {} for key in nodes}
    for e in flow.edges:
        if e.source not in nodes or e.target not in nodes or e.port in out[e.source]:
            raise ValueError("连线端点不存在或出口重复")
        out[e.source][e.port] = e.target
    return nodes, out


def validate(flow):
    """拓扑遍历取所有前驱的公共祖先，防止引用另一分支中未执行的输出。"""
    nodes, out = structure(flow)
    starts = [n for n in flow.nodes if n.kind == "START"]
    if len(starts) != 1 or not any(n.kind == "END" for n in flow.nodes):
        raise ValueError("需要唯一的开始节点和至少一个结束节点")
    root = starts[0]
    names = inputs(root)
    if len(names) != len(set(names)) or any(
        not re.fullmatch(KEY, k) or k in ("constructor", "prototype") for k in names
    ):
        raise ValueError("入参须用不重复的小写英文名，可包含数字和下划线")
    for n in flow.nodes:
        if n.kind == "AGENT":
            schema_for(n)
    parents = {k: set() for k in nodes}
    for k, n in nodes.items():
        ports = (
            {"yes", "no"}
            if n.kind in ("CONDITION", "APPROVAL")
            else set()
            if n.kind == "END"
            else {"next"}
        )
        if set(out[k]) != ports:
            raise ValueError(f"{n.title} 需连接全部出口")
        for t in out[k].values():
            parents[t].add(k)
    if parents[root.id]:
        raise ValueError("开始节点不能有入边")
    known = {}
    for _ in nodes:
        key = next(
            (k for k in nodes if k not in known and parents[k] <= known.keys()), None
        )
        if key is None:
            raise ValueError("存在循环连线，当前只支持无环流程")
        n = nodes[key]
        if key != root.id and not parents[key]:
            raise ValueError(f"{n.title} 未接入主流程")
        ancestors = (
            set.intersection(*(known[p] for p in parents[key]))
            if parents[key]
            else set()
        )
        known[key] = ancestors | {key}
        if n.kind != "AI" and (n.model_ref or n.prompt_ref):
            raise ValueError("只有大模型节点可以绑定模型与提示词资源")
        if n.kind not in ("AI", "HTTP") and (n.retries or n.on_error != "stop"):
            raise ValueError("仅外部调用节点支持自动重试与兜底")
        if n.on_error == "fallback":
            fallback = json.loads(n.fallback)
            stringify(fallback)
            if (
                not isinstance(fallback, dict)
                or not set(schema_for(n)["outputs"]) <= fallback.keys()
            ):
                raise ValueError("兜底 JSON 缺少节点输出字段")
        fields = schema_for(n)["fields"]
        if not n.title.strip() or set(n.config) != set(fields):
            raise ValueError(f"{key} 名称或配置不完整")
        for f, definition in fields.items():
            v = n.config[f]
            if n.prompt_ref and f == "system":
                continue
            if (
                not v.strip()
                and f not in ("inputs", "key")
                and not (n.kind == "HTTP" and f == "query")
                and not (n.kind == "AI" and n.prompt_ref and f == "system")
            ):
                raise ValueError(f"{n.title} 请填写{definition[0]}")
            if len(definition) > 2 and v not in definition[2]:
                raise ValueError(f"{n.title} 选项不合法")
            if v.count("${") > 64:
                raise ValueError("单个参数最多引用 64 次变量")
            if "${" in REF.sub("", v) or (
                f in ("endpoint", "inputs", "child", "second", "kb", "limit")
                and "${" in v
            ):
                raise ValueError(f"{n.title} 变量格式不正确")
            for ref in REF.findall(v):
                source, _, field = ref.partition(".")
                fields_out = (
                    names
                    if source == root.id
                    else schema_for(nodes[source])["outputs"]
                    if source in nodes
                    else []
                )
                if source not in ancestors or field not in fields_out:
                    raise ValueError(
                        f"{n.title} 无法引用 {ref}，请选用所有路径都经过的上游输出"
                    )
        if (
            n.kind == "TOOL"
            and n.config["tool"] == "json_field"
            and not n.config["key"]
        ):
            raise ValueError("请填写 JSON 字段名")
        if n.kind == "HTTP":
            stringify(json.loads(n.config["sample"]))
    return root, out


def render(text, outputs):
    def lookup(m):
        node, field = m.group(1).split(".")
        return outputs[node][field]

    m = REF.fullmatch(text)
    return lookup(m) if m else REF.sub(lambda x: stringify(lookup(x)), text)


def compile_flow(flow, saver, ctx, record):
    root, out = validate(flow)
    graph = StateGraph(State)

    def executor(n):
        def execute(state):
            begin = perf_counter()
            params = {}
            local = {**ctx, "node": n.id, "inputs": state["inputs"], "spec": n}
            try:
                params = {
                    k: render(v, state["outputs"])
                    for k, v in n.config.items()
                    if not (n.prompt_ref and k == "system")
                }
                if n.prompt_ref:
                    template = ctx["assets"][n.prompt_ref]["body"]
                    params["system"] = template["system"]
                    params["prompt"] = template["user"].replace(
                        "{{input}}", stringify(params["prompt"])
                    )
                if len(stringify(params).encode()) > 262144:
                    raise ValueError("解析后的输入超过 256 KB")
                for attempt in range(n.retries + 1):
                    if "budget" in ctx:
                        ctx["budget"].consume(n.kind == "AI" and ctx["external"])
                    try:
                        result = REGISTRY[n.kind]["fn"](params, local)
                        if attempt:
                            result["_attempts"] = attempt + 1
                        break
                    except (httpx.HTTPError, ModelProviderError) as error:
                        # 配置错误、鉴权拒绝和重定向不可当成有效的业务结果。
                        status = (
                            error.response.status_code
                            if isinstance(error, httpx.HTTPStatusError)
                            else getattr(error, "status_code", None)
                        )
                        if (
                            status is not None
                            and status < 500
                            and status not in (408, 429)
                        ):
                            raise ValueError(
                                f"外部服务拒绝请求（HTTP {status}），请检查接口配置和权限"
                            ) from None
                        if attempt < n.retries:
                            time.sleep(0.2 * (2**attempt))
                            continue
                        if n.on_error != "fallback":
                            raise
                        result = {
                            **json.loads(n.fallback),
                            "_fallback": type(error).__name__,
                            "_attempts": attempt + 1,
                        }
                if len(stringify(result).encode()) > 131072:
                    raise ValueError("节点输出超过 128 KB")
            except GraphInterrupt:
                raise
            except Exception as exc:
                record(
                    n,
                    params if len(str(params)) < 262144 else {},
                    {},
                    round((perf_counter() - begin) * 1000, 2),
                    type(exc).__name__,
                )
                raise
            record(n, params, result, round((perf_counter() - begin) * 1000, 2), None)
            update = {"outputs": {**state["outputs"], n.id: result}}
            if n.kind in ("CONDITION", "APPROVAL"):
                update["route"] = (
                    "yes" if result.get("matched", result.get("approved")) else "no"
                )
            if n.kind == "END":
                update["result"] = result
            return update

        return execute

    graph.add_edge(START, root.id)
    for n in flow.nodes:
        graph.add_node(n.id, executor(n))
        links = out[n.id]
        if not links:
            graph.add_edge(n.id, END)
        elif "next" in links:
            graph.add_edge(n.id, links["next"])
        else:
            graph.add_conditional_edges(n.id, lambda state: state["route"], links)
    return graph.compile(checkpointer=saver)
