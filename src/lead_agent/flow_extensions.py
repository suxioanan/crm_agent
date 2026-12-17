"""只读引用已发布子图，入队时解析整个依赖树；同一任务不跟随版本变化。"""

import json
import re
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Lock

from lead_agent.cos_nodes import install_cos, obj
from lead_agent.studio_assets import connections, generate, lookup


def install(register):
    register(
        "KNOWLEDGE",
        "知识库检索",
        ["hits", "context", "count"],
        {
            "kb": ["知识库版本", ""],
            "query": ["检索问题", ""],
            "limit": ["最多返回段落数", "3"],
        },
    )(retrieve)
    register(
        "SUB_WORKFLOW",
        "子工作流",
        ["result", "steps"],
        {"child": ["已发布流程", ""], "value": ["子流程输入", ""]},
    )(sub)
    register(
        "LOOP",
        "循环",
        ["results", "count", "steps"],
        {
            "child": ["循环体工作流", ""],
            "value": ["数组或 JSON 数组", ""],
            "workers": ["并发数", "1", ["1", "2", "4"]],
        },
    )(loop)
    register(
        "PARALLEL",
        "并行分支",
        ["left", "right", "steps"],
        {
            "child": ["分支 A", ""],
            "second": ["分支 B", ""],
            "value": ["两个分支的共同输入", ""],
        },
    )(parallel)
    install_cos(register)


def retrieve(c, ctx):
    version = ctx["assets"][c["kb"]]
    chunks = [
        s.strip() for s in re.split(r"\n\s*\n", version["body"]["text"]) if s.strip()
    ]
    query = str(c["query"]).strip().lower()
    words = set(re.findall(r"(?=([\u4e00-\u9fff]{2}))", query))
    words = {query, *re.findall("[a-z0-9_]+", query), *filter(None, words)}
    words.discard("")
    hits = []
    for i, text in enumerate(chunks, 1):
        score = sum(len(w) for w in words if w in text.lower())
        if score:
            hits.append(
                dict(source=version["ref"], paragraph=i, text=text, score=score)
            )
    hits = sorted(hits, key=lambda h: -h["score"])[: int(c["limit"])]
    return dict(hits=hits, context="\n".join(r["text"] for r in hits), count=len(hits))


def prepare(db, tenant, key, flow, external=False, default=False):
    from lead_agent.agents.lead_discovery.workflows import initial
    from lead_agent.flow_engine import (
        Definition,
        agent_options,
        endpoints,
        restore_definition,
        validate,
    )

    assets, children, agents = {}, {}, {}
    available = agent_options(db)

    traversed = set()

    def visit(definition, path, parallel=False):
        stamp = (tuple(path), parallel, definition.model_dump_json())
        if stamp in traversed:
            return
        traversed.add(stamp)
        if len(traversed) > 80:
            raise ValueError("子图依赖过多")
        validate(definition)
        for n in definition.nodes:
            c = n.config
            if n.kind == "APPROVAL" and len(path) > 1:
                raise ValueError("有审批的流程请作为主流程，子流程不能等待审批")
            if n.kind == "AGENT":
                code = c["agent_id"]
                if code not in available:
                    raise ValueError("该 Agent 不可用")
                if code not in agents:
                    row = db.execute(
                        """SELECT version,definition FROM workflow_version WHERE tenant_id=?
                    AND agent_code=? AND version>0 ORDER BY version DESC LIMIT 1""",
                        (tenant, code),
                    ).first()
                    agents[code] = (
                        dict(version=row["version"], flow=json.loads(row["definition"]))
                        if row
                        else dict(version=1, flow=initial().model_dump())
                    )
            if n.kind == "KNOWLEDGE":
                assets[c["kb"]] = lookup(db, tenant, c["kb"], "knowledge")
                if not 1 <= int(c["limit"]) <= 20:
                    raise ValueError("检索条数须为 1 至 20")
            if n.kind == "AI":
                alias = "default"
                for k in ["prompt", "model"]:
                    ref = getattr(n, k + "_ref")
                    if ref:
                        assets[ref] = lookup(db, tenant, ref, k)
                        if k == "model":
                            alias = assets[ref]["body"]["connection"]
                if external and not (
                    default if alias == "default" else alias in connections()
                ):
                    raise ValueError("模型连接未启用")
            if external and n.kind == "HTTP" and c["endpoint"] not in endpoints():
                raise ValueError("未配置 HTTP 接口别名")
            if n.kind in ("LOOP", "PARALLEL", "SUB_WORKFLOW"):
                if len(path) >= 4:
                    raise ValueError("子流程最多嵌套三层")
                concurrent = (
                    n.kind == "PARALLEL" or n.kind == "LOOP" and c["workers"] != "1"
                )
                if parallel and concurrent:
                    raise ValueError("并发分支内请使用串行循环或普通子流程")
                for prop in ["child", "second"] if n.kind == "PARALLEL" else ["child"]:
                    ref = c[prop]
                    child, _, v = ref.partition("@")
                    if not re.fullmatch(r"wf_[a-f0-9]{32}", child) or not re.fullmatch(
                        "[1-9][0-9]{0,7}", v
                    ):
                        raise ValueError("请选择已发布子流程版本")
                    if child in path:
                        raise ValueError("不能递归调用工作流")
                    row = db.execute(
                        "SELECT definition FROM workflow_version WHERE tenant_id=? AND agent_code=? AND version=?",
                        (tenant, child, int(v)),
                    ).first()
                    if not row:
                        raise ValueError("找不到该租户的子流程版本")
                    raw = restore_definition(json.loads(row["definition"]))
                    if len(children) >= 24 and ref not in children:
                        raise ValueError("子流程数量过多")
                    children[ref] = raw
                    visit(
                        Definition.model_validate(raw),
                        path + [child],
                        parallel or concurrent,
                    )

    visit(flow, [key])
    dependencies = dict(children=children, assets=assets, bindings=agents)
    if len(json.dumps(dependencies, ensure_ascii=False).encode()) > 1500000:
        raise ValueError("任务依赖超过 1.5 MB，请缩小工作流或知识库")
    return dependencies


class Budget:
    def __init__(self, limit):
        self.lock = Lock()
        self.remaining = 500
        self.calls = limit

    def consume(self, model):
        with self.lock:
            if self.remaining <= 0 or model and self.calls <= 0:
                raise ValueError("超出本次运行的节点或模型调用上限")
            self.remaining -= 1
            if model:
                self.calls -= 1


def invoke(ref, value, ctx, index):
    from lead_agent.flow_engine import Definition, compile_flow, inputs, validate

    definition = Definition.model_validate(ctx["children"][ref])
    root, _ = validate(definition)
    names = inputs(root)
    if len(names) == 1:
        data = {names[0]: value}
    else:
        data = obj(value) if names else {}
        if not isinstance(data, dict) or set(data) != set(names):
            raise ValueError(f"{definition.title} 需要输入字段 {names}")
    steps = []

    def collect(n, params, result, ms, error):
        steps.append(dict(node=n.id, title=n.title, ms=ms, error=error))

    local = {**ctx, "path": ctx.get("path", "") + ctx["node"] + "/" + str(index) + "/"}
    app = compile_flow(definition, False, local, collect)
    state = app.invoke({"inputs": data, "outputs": {}}, config={"recursion_limit": 90})
    return state["result"]["result"], dict(flow=ref, index=index, trace=steps)


def sub(c, ctx):
    value, steps = invoke(c["child"], c["value"], ctx, 0)
    return dict(result=value, steps=[steps])


def loop(c, ctx):
    items = obj(c["value"])
    if not isinstance(items, list) or len(items) > 50:
        raise ValueError("循环需要不超过 50 项的 JSON 数组")

    def one(pair):
        i, item = pair
        return invoke(c["child"], item, ctx, i)

    if c["workers"] == "1":
        rows = list(map(one, enumerate(items)))
    else:
        # 只投递当前并发窗口。发现错误后不再向外部服务发送后续批次。
        workers = int(c["workers"])
        rows = [None] * len(items)
        pairs = iter(enumerate(items))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {}

            def fill():
                while len(pending) < workers:
                    pair = next(pairs, None)
                    if pair is None:
                        return
                    pending[pool.submit(one, pair)] = pair[0]

            fill()
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    i = pending.pop(future)
                    try:
                        rows[i] = future.result()
                    except Exception as exc:
                        for other in pending:
                            other.cancel()
                        raise ValueError(
                            f"循环第 {i + 1} 项执行失败（{type(exc).__name__}）"
                        ) from exc
                fill()
    return dict(
        results=[v for v, _ in rows], steps=[s for _, s in rows], count=len(items)
    )


def parallel(c, ctx):
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(invoke, c[k], c["value"], ctx, k) for k in ("child", "second")
        ]
        values = []
        for branch, future in zip(("A", "B"), jobs):
            try:
                values.append(future.result())
            except Exception as exc:
                for job in jobs:
                    job.cancel()
                raise ValueError(
                    f"并行分支 {branch} 执行失败（{type(exc).__name__}）"
                ) from exc
        a, b = values
    return dict(left=a[0], right=b[0], steps=[a[1], b[1]])


def model_call(c, ctx, schema):
    node = ctx["spec"]
    profile = ctx["assets"][node.model_ref]["body"] if node.model_ref else None
    return generate(ctx, str(c["system"]), str(c["prompt"]), schema, profile)
