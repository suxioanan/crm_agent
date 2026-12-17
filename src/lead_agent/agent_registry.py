"""基于类装饰器和包扫描的调试 Agent 注册中心。API 和 Worker 共用。"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import pkgutil
import re
from dataclasses import dataclass
from typing import ClassVar

from langgraph.graph import StateGraph
from pydantic import BaseModel

PREFIX = "agent:"
RESERVED = {"lead_discovery", "ppvvcc_v1"}


# 2026-12-17 仅拆包。对已经逐项比对过的完整指纹保留旧版本号，
# 使在途任务、检查点和跨周期基线继续有效。后续源码变动仍会生成新版本。
_PACKAGE_MOVE = {
    # ppvvcc
    "4ae67104702b2ba0d74b362660298fa57f993ea97adca7504256f1405ca9e8e5": "5b8d67fbf2f5d23d9546b1bc142a759a60bd89ad87b0923a97a21f802dd448f0",
    # ppvvcc_replay
    "92329fe9a3cd754c5792f28e54c606a1393ca70084b09408b90487239ac004d3": "93a8f85402c58bebd998257b217d8eda7620f6d98423ae2e5d586cbfee11dfcd",
    # quote_review
    "0f3f767ca137c0e95a0071464d623327330a94b6f03250f07f3ead2faa167918": "42353e0494a73857ad806f260e48605382fef2bf1c4df8ad8a50b77a51d53734",
}


class BaseAgent:
    """每次执行创建新实例。构图必须无副作用，运行状态放在 LangGraph State 中。"""

    __agent__: ClassVar[dict]
    # 运行时由 Worker 注入，构图和离线运行时为 None。
    model = None
    uses_model = False

    def build_graph(self) -> StateGraph:
        raise NotImplementedError


def register_agent(
    *,
    code: str,
    name: str,
    input_schema: type[BaseModel],
    output_schema: type[BaseModel] | None = None,
    version: int = 1,
    category: str = "业务分析",
    description: str = "",
    sample: dict | None = None,
):
    """只声明元数据，不在导入时启动执行或连接数据库。"""

    def decorate(cls):
        if (
            not issubclass(cls, BaseAgent)
            or not re.fullmatch("[a-z][a-z0-9_]{0,47}", code)
            or code in RESERVED
        ):
            raise ValueError(f"Agent 类型或编码不合法、与内置编码冲突: {code}")
        if (
            not 1 <= len(name.strip()) <= 100
            or type(version) != int
            or not 1 <= version <= 2147483647
        ):
            raise ValueError(f"{code} 名称或版本无效")
        cls.__agent__ = dict(
            code=code,
            title=name,
            version=version,
            category=category,
            description=description,
            input_schema=input_schema,
            output_schema=output_schema,
            sample=sample,
        )
        return cls

    return decorate


def source(fn):
    try:
        return inspect.getsource(fn)
    except (OSError, TypeError):
        return ""


@dataclass(frozen=True)
class Definition:
    cls: type[BaseAgent]
    meta: dict
    graph: dict
    revision: str

    def compile(self, saver=None, model=None):
        instance = self.cls()
        instance.model = model
        builder = instance.build_graph()
        if not isinstance(builder, StateGraph):
            builder = getattr(builder, "builder", None)
        if not isinstance(builder, StateGraph):
            raise TypeError("build_graph 必须返回 StateGraph 或编译后的 StateGraph")
        return builder.compile(checkpointer=saver)

    @property
    def fields(self):
        return self.cls.__agent__

    def parse(self, raw):
        item = self.fields["input_schema"].model_validate(raw)
        return item.model_dump(mode="json")

    def result(self, state):
        model = self.fields["output_schema"]
        if model is None:
            return state
        values = {field: state[field] for field in model.model_fields if field in state}
        return model.model_validate(values, by_name=True).model_dump(
            mode="json", by_alias=True
        )


def describe(cls):
    fields = cls.__agent__
    meta = {
        k: fields[k] for k in ("code", "title", "category", "description", "version")
    }
    inputs = fields["input_schema"].model_json_schema()
    if inputs.get("type") != "object":
        raise ValueError("Agent 输入必须为 Pydantic 对象")
    output = fields["output_schema"]
    temp = Definition(cls, meta, {}, "")
    compiled = temp.compile()
    diagram = compiled.get_graph()
    nodes = []
    for key, node in diagram.nodes.items():
        if key in ("__start__", "__end__"):
            continue
        data = node.data
        fn = getattr(data, "func", None) or getattr(data, "afunc", None)
        attr = node.metadata or {}
        nodes.append(
            dict(
                id=key,
                **({"order": attr["order"]} if "order" in attr else {}),
                title=attr.get("title", key),
                description=attr.get("description")
                or (inspect.getdoc(fn) if fn else "")
                or "",
                source=source(fn),
            )
        )
    sample = (
        fields["input_schema"]
        .model_validate(fields["sample"])
        .model_dump(mode="json", by_alias=True)
        if fields["sample"] is not None
        else None
    )
    graph = dict(
        nodes=nodes,
        edges=[
            dict(
                source=e.source,
                target=e.target,
                conditional=e.conditional,
                label=str(e.data or ""),
            )
            for e in diagram.edges
        ],
        inputs=inputs,
        outputs=output.model_json_schema() if output else None,
        sample=sample,
        source=source(getattr(cls, "graph_source", cls.build_graph)),
    )
    if getattr(cls, "examples", None):
        graph["examples"] = [
            fields["input_schema"]
            .model_validate(v)
            .model_dump(mode="json", exclude_none=True)
            for v in cls.examples
        ]
    if getattr(cls, "rubric", None):
        graph["rubric"] = cls.rubric
    if getattr(cls, "requires_model", False):
        meta["requires_model"] = True
    meta.update(
        nodes=len(nodes),
        input="、".join(v.get("title", k) for k, v in inputs["properties"].items()),
        page="generic",
        uses_model=cls.uses_model,
    )
    fingerprint = json.dumps(
        [
            meta,
            graph,
            source(inspect.getmodule(cls)),
            *[source(module) for module in getattr(cls, "revision_modules", ())],
        ],
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
    )
    digest = hashlib.sha256(fingerprint.encode()).hexdigest()
    # 文案不影响执行语义，单独装配以兼容在途检查点。
    module = inspect.getmodule(cls)
    package = getattr(module, "__package__", None)
    labels = getattr(importlib.import_module(package), "BRANCH_LABELS", {}) if package else {}
    for edge in graph["edges"]:
        if not edge["conditional"]:
            continue
        start, end = edge["source"], edge["target"]
        node_labels = (diagram.nodes[start].metadata or {}).get("branch_labels", {})
        label = node_labels.get(end) or labels.get(start, {}).get(end)
        target_title = (diagram.nodes[end].metadata or {}).get("title", end)
        edge["label"] = str(label or edge["label"] or target_title)
    return Definition(cls, meta, graph, _PACKAGE_MOVE.get(digest, digest))


def discover(package="lead_agent.agents"):
    """按包名稳定扫描。冲突、无效图或错误样例在启动时直接报出。"""
    root = importlib.import_module(package)
    modules = [root] + [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(root.__path__, root.__name__ + ".")
        if not info.name.split(".")[-1].startswith("_")
    ]
    result = {}
    for module in modules:
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__ or "__agent__" not in vars(cls):
                continue
            definition = describe(cls)
            code = definition.meta["code"]
            if code in result:
                raise ValueError(
                    f"重复 Agent 编码 {code}: {result[code].cls.__module__} 和 {module.__name__}"
                )
            result[code] = definition
    return result
