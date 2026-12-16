import React, { useEffect, useState, useRef } from "react";
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  Controls,
  Handle,
  Position,
  MarkerType,
  useReactFlow,
} from "@xyflow/react";
import {
  Play,
  Flag,
  BrainCircuit,
  Globe,
  Boxes,
  Wrench,
  GitBranch,
  UserCheck,
  Plus,
  ChevronLeft,
  Trash2,
  Save,
  UploadCloud,
  CheckCircle2,
  Workflow,
  History,
  ArrowRight,
  X,
  GripVertical,
  Repeat2,
  Split,
  BookOpen,
  Network,
  MessagesSquare,
  Target,
  ChartNoAxesCombined,
  ListChecks,
  ClipboardList,
  SearchCheck,
} from "lucide-react";
import { Json } from "./Inspector";
import "./flowstudio.css";

const icons = {
  START: Play,
  END: Flag,
  CONDITION: GitBranch,
  APPROVAL: UserCheck,
  AI: BrainCircuit,
  AGENT: Boxes,
  TOOL: Wrench,
  HTTP: Globe,
  LOOP: Repeat2,
  PARALLEL: Split,
  KNOWLEDGE: BookOpen,
  SUB_WORKFLOW: Network,
  YUNKE: MessagesSquare,
  HISTORY: History,
  MATCH: Target,
  OPPORTUNITY: Target,
  PPVVCC: ChartNoAxesCombined,
  GAP: ListChecks,
  PLAN: ClipboardList,
  RECHECK: SearchCheck,
};
const options = {
  trim: "清除首尾空格",
  length: "计算长度",
  uppercase: "转换大写",
  json_field: "读取 JSON 字段",
  contains: "包含",
  eq: "等于",
  gte: "大于等于",
  gt: "大于",
  lt: "小于",
};
const statuses = {
  WAITING: "待审批",
  QUEUED: "排队中",
  RUNNING: "执行中",
  FAILED: "失败",
  COMPLETED: "已完成",
  EXPIRED: "执行超时",
};
const split = (v) =>
  (v || "")
    .split(/[,，、]/)
    .map((s) => s.trim())
    .filter(Boolean);
const ports = (k) =>
  k === "END"
    ? []
    : k === "APPROVAL" || k === "CONDITION"
      ? ["yes", "no"]
      : ["next"];
const label = (k, p) =>
  p === "next"
    ? "下一步"
    : k === "APPROVAL"
      ? p === "yes"
        ? "通过"
        : "拒绝"
      : p === "yes"
        ? "满足"
        : "不满足";
const variable = (id, key) => "$" + "{" + id + "." + key + "}";
function card({ data: d }) {
  const Icon = icons[d.kind];
  return (
    <div
      className={["sfNode", d.kind, d.phase, d.chosen ? "chosen" : ""].join(
        " ",
      )}
    >
      {d.kind !== "START" && <Handle type="target" position={Position.Left} />}
      <div>
        <Icon />
        <strong>{d.title || "未命名"}</strong>
        {d.phase === "done" && <CheckCircle2 />}
      </div>
      <small>{d.kind === "AGENT" ? d.agentLabel : d.id}</small>
      {ports(d.kind).map((p, i, a) => (
        <Handle
          key={p}
          id={p}
          type="source"
          position={Position.Right}
          style={{
            top: a.length === 1 ? "50%" : i ? "76%" : "24%",
            background: i ? "#d58b2b" : "#0b9784",
          }}
        />
      ))}
    </div>
  );
}
const types = { studio: card };
function node(reg, kind, id, x, y, extra = {}) {
  const meta = reg[kind];
  return {
    kind,
    id,
    x,
    y,
    title: meta.title,
    config: {
      ...Object.fromEntries(
        Object.entries(meta.fields).map(([k, f]) => [k, f[1]]),
      ),
      ...extra,
    },
  };
}
const examplePage = JSON.stringify(
  {
    items: [
      ["e1", "夏天棚里过热，准备采购两套温控设备做试点。", "text"],
      ["e2", "预算还要审批，验收日期待定。", "text"],
      ["e3", "", "voice"],
    ].map(([record_id, text, media_kind]) => ({
      source_id: "yunke_warehouse",
      dataset: "yunke_wechat_message",
      record_id,
      payload: {
        company_code: "demo",
        sales_id: "sales01",
        account_id: "wx01",
        peer_id: "customer01",
        direction: "customer",
        text,
        media_kind,
      },
    })),
  },
  null,
  2,
);
const templates = {
  cos: "云客商机",
  clean: "文本标准化",
  sample: "使用线索模板",
  blank: "新建空白工作流",
};
function ResourceSelect({ title, items, value, onChange, empty }) {
  return (
    <label>
      {title}
      <select value={value || ""} onChange={(e) => onChange(e.target.value)}>
        <option value="">{empty}</option>
        {items.map((a) => (
          <option key={a.ref} value={a.ref}>
            {a.title} · V{a.version}
            {a.inputs ? " · " + a.inputs : ""}
          </option>
        ))}
      </select>
    </label>
  );
}
function preset(reg, type) {
  const make = (...args) => node(reg, ...args);
  const nodes = [
    make("START", "start", 0, 110),
    make("END", "end", 340, 110, { result: variable("start", "message") }),
  ];
  let edges = [];
  if (type === "clean") {
    return {
      title: "文本标准化",
      nodes: [
        nodes[0],
        make("TOOL", "clean", 280, 110, {
          tool: "uppercase",
          text: variable("start", "message"),
        }),
        make("END", "end", 560, 110, { result: variable("clean", "value") }),
      ],
      edges: [
        { source: "start", target: "clean", port: "next" },
        { source: "clean", target: "end", port: "next" },
      ],
    };
  }
  if (type === "cos") {
    const evidence = variable("yunke", "evidence");
    return {
      title: "云客采购线索与行动计划",
      nodes: [
        make("START", "start", 0, 0, { inputs: "evidence_page" }),
        make("YUNKE", "yunke", 270, 0, {
          page: variable("start", "evidence_page"),
          company: "demo",
          sales: "sales01",
          account: "wx01",
          peer: "customer01",
        }),
        make("OPPORTUNITY", "facts", 540, 0, { evidence }),
        make("CONDITION", "check", 810, 0, {
          left: variable("facts", "detected"),
          op: "eq",
          right: "true",
        }),
        make("END", "skip", 1090, 120, { result: variable("facts", "status") }),
        make("PPVVCC", "dims", 0, 260, { evidence }),
        make("GAP", "gaps", 270, 260, {
          dimensions: variable("dims", "dimensions"),
        }),
        make("PLAN", "plan", 540, 260, {
          gaps: variable("gaps", "gaps"),
          owner: "sales01",
        }),
        make("APPROVAL", "confirm", 810, 260, {
          question:
            "是否确认这 " +
            variable("plan", "count") +
            " 项行动建议？请先点击行动计划核查证据。",
        }),
        make("END", "accepted", 1090, 260, {
          result: variable("plan", "tasks"),
        }),
        make("END", "declined", 1090, 420, { result: "退回补证" }),
      ].map((x) => ({
        ...x,
        title:
          { skip: "待核查", accepted: "输出计划草案", declined: "退回补证" }[
            x.id
          ] || x.title,
      })),
      edges: [
        ["start", "yunke"],
        ["yunke", "facts"],
        ["facts", "check"],
        ["check", "dims", "yes"],
        ["check", "skip", "no"],
        ["dims", "gaps"],
        ["gaps", "plan"],
        ["plan", "confirm"],
        ["confirm", "accepted", "yes"],
        ["confirm", "declined", "no"],
      ].map(([source, target, port = "next"]) => ({ source, target, port })),
    };
  }
  if (type === "sample") {
    nodes[0].config.inputs = "industry";
    nodes[1] = {
      ...nodes[1],
      x: 860,
      y: 0,
      config: { result: variable("lead", "companies") },
    };
    nodes.push(
      make("AGENT", "lead", 280, 110, {
        agent_id: "lead_discovery",
        industry: variable("start", "industry"),
      }),
      make("APPROVAL", "review", 560, 110, {
        question:
          "找到 " + variable("lead", "count") + " 家企业，确认输出名单吗？",
      }),
      make("END", "rejected", 860, 225, { result: "审批未通过" }),
    );
    nodes.at(-1).title = "退回";
    nodes[2].title = "企业线索发现";
    edges = [
      ["start", "lead"],
      ["lead", "review"],
      ["review", "end", "yes"],
      ["review", "rejected", "no"],
    ].map(([source, target, port = "next"]) => ({ source, target, port }));
  }
  return {
    title: type === "sample" ? "企业线索筛选与审批" : "未命名工作流",
    nodes,
    edges,
  };
}

function Board({ flow, choose, active, patch, add, run, agents }) {
  const rf = useReactFlow();
  const [selected, edge] = useState("");
  const nodes = flow.nodes.map((n) => ({
    id: n.id,
    type: "studio",
    position: { x: n.x, y: n.y },
    initialWidth: 204,
    initialHeight: 82,
    data: {
      ...n,
      agentLabel: n.config.agent_id
        ? (run?.bindings?.[n.config.agent_id]
            ? "V" + run.bindings[n.config.agent_id].version + " · "
            : "") +
          (n.title === agents[n.config.agent_id]?.title
            ? n.config.agent_id
            : agents[n.config.agent_id]?.title || n.config.agent_id)
        : "请选择 Agent",
      chosen: active === n.id,
      phase:
        run?.pending?.node === n.id
          ? "waiting"
          : run?.trace.find((e) => e.node === n.id)?.error
            ? "bad"
            : run?.trace.some((e) => e.node === n.id)
              ? "done"
              : "",
    },
  }));
  const edges = flow.edges.map((e) => {
    const id = e.source + "-" + e.port,
      source = flow.nodes.find((n) => n.id === e.source);
    const step = run?.trace.find((r) => r.node === e.source);
    const traversed =
      step &&
      !step.error &&
      (e.port === "next" ||
        e.port ===
          ((step.output.matched ?? step.output.approved) ? "yes" : "no"));
    const color = run
      ? traversed
        ? "#069677"
        : "#b6c4ce"
      : selected === id
        ? "#dc4949"
        : e.port === "no"
          ? "#c98022"
          : "#478f94";
    return {
      ...e,
      id,
      sourceHandle: e.port,
      type: "smoothstep",
      label: e.port === "next" ? "" : label(source.kind, e.port),
      style: { stroke: color, strokeWidth: 2 },
      markerEnd: { type: MarkerType.ArrowClosed, color },
    };
  });
  useEffect(() => {
    const t = setTimeout(
      () => rf.fitView({ padding: 0.16, maxZoom: 1.15 }),
      80,
    );
    return () => clearTimeout(t);
  }, [nodes.length, run?.id]);
  return (
    <div
      className="sfBoard"
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        const k = e.dataTransfer.getData("application/studio");
        if (!run && Object.hasOwn(icons, k))
          add(
            k,
            rf.screenToFlowPosition({ x: e.clientX - 85, y: e.clientY - 30 }),
          );
      }}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={types}
        fitView
        fitViewOptions={{ maxZoom: 1.15 }}
        minZoom={0.12}
        maxZoom={1.8}
        nodesDraggable={!run}
        nodesConnectable={!run}
        deleteKeyCode={null}
        elementsSelectable={false}
        onNodeClick={(_, n) => {
          choose(n.id);
          edge("");
        }}
        onPaneClick={() => edge("")}
        onEdgeClick={(_, e) => edge(e.id)}
        onNodesChange={(changes) => {
          if (run) return;
          const moves = changes.filter((c) => c.position);
          if (moves.length)
            patch({
              nodes: flow.nodes.map((n) => ({
                ...n,
                ...moves.find((c) => c.id === n.id)?.position,
              })),
            });
        }}
        onConnect={(c) => {
          if (!run && c.source !== c.target)
            patch({
              edges: [
                ...flow.edges.filter(
                  (e) => e.source !== c.source || e.port !== c.sourceHandle,
                ),
                { source: c.source, target: c.target, port: c.sourceHandle },
              ],
            });
        }}
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={18} color="#b9cede" />
        <Controls showInteractive={false} />
      </ReactFlow>
      {!run && selected && edges.some((e) => e.id === selected) && (
        <button
          className="sfDelete outline"
          onClick={() => {
            patch({
              edges: flow.edges.filter(
                (e) => e.source + "-" + e.port !== selected,
              ),
            });
            edge("");
          }}
        >
          <Trash2 />
          删除连线
        </button>
      )}
    </div>
  );
}

// 仅列出所有到达当前节点的路径都能提供的字段。最终有效性由服务端再次校验。
function upstream(flow, id) {
  const known = new Map();
  for (let step = 0; step < flow.nodes.length; step++) {
    const before = known.size;
    for (const node of flow.nodes) {
      if (known.has(node.id)) continue;
      const prev = flow.edges
        .filter((e) => e.target === node.id)
        .map((e) => e.source);
      if (!prev.every((k) => known.has(k))) continue;
      const ancestors = prev.length
        ? [...known.get(prev[0])].filter((k) =>
            prev.every((p) => known.get(p).has(k)),
          )
        : [];
      if (node.id === id) return ancestors;
      known.set(node.id, new Set([...ancestors, node.id]));
    }
    if (before === known.size) break;
  }
  return [];
}

function Config({ flow, n, reg, patch, choose, agents, lib }) {
  const selected = agents[n.config.agent_id];
  const fields =
    n.kind === "AGENT" ? selected?.fields || {} : reg[n.kind].fields;
  function bindAgent(code) {
    const target = agents[code];
    const config = { agent_id: code };
    for (const [key, field] of Object.entries(target?.fields || {}))
      config[key] = field[1];
    const automatic = ["Agent", "企业线索 Agent", selected?.title].includes(
      n.title,
    );
    change({ config, title: automatic ? target?.title || "Agent" : n.title });
  }
  const change = (part) =>
    patch({
      nodes: flow.nodes.map((x) => (x.id === n.id ? { ...x, ...part } : x)),
    });
  const set = (k, v) => change({ config: { ...n.config, [k]: v } });
  const out = (x) =>
    x.kind === "START"
      ? split(x.config.inputs)
      : x.kind === "AGENT"
        ? agents[x.config.agent_id]?.outputs || []
        : reg[x.kind].outputs;
  const sources = new Set(upstream(flow, n.id));
  const refs = flow.nodes
    .filter((x) => sources.has(x.id))
    .flatMap((x) =>
      out(x).map((f) => ({
        name: x.title + " · " + f,
        value: variable(x.id, f),
      })),
    );
  return (
    <div className="sfConfig">
      <div className="row">
        <h3>{reg[n.kind].title}</h3>
        {n.kind !== "START" && (
          <button
            title="删除节点"
            onClick={() => {
              patch({
                nodes: flow.nodes.filter((x) => x !== n),
                edges: flow.edges.filter(
                  (e) => e.source !== n.id && e.target !== n.id,
                ),
              });
              choose("start");
            }}
          >
            <Trash2 />
          </button>
        )}
      </div>
      <code>{n.id}</code>
      <label>
        节点名称
        <input
          value={n.title}
          maxLength={80}
          onChange={(e) => change({ title: e.target.value })}
        />
      </label>
      {n.kind === "AGENT" && (
        <>
          <label>
            选择 Agent
            <select
              value={n.config.agent_id || ""}
              onChange={(e) => bindAgent(e.target.value)}
            >
              <option value="">请选择 Agent</option>
              {Object.entries(agents).map(([code, item]) => (
                <option key={code} value={code}>
                  {item.title} · V{item.version}
                </option>
              ))}
            </select>
          </label>
          <p>
            {selected
              ? selected.description
              : Object.keys(agents).length
                ? "选择已注册的 Agent 后配置输入和输出。"
                : "暂无已注册且支持调用的 Agent。"}
          </p>
        </>
      )}
      {n.kind === "HTTP" && (
        <p>真实请求仅允许服务端登记的 GET 接口，参数名为 q。</p>
      )}
      {n.kind === "AI" && (
        <>
          <ResourceSelect
            title="模型版本"
            items={lib.assets.filter((a) => a.kind === "model")}
            value={n.model_ref}
            onChange={(model_ref) => change({ model_ref })}
            empty="服务端默认"
          />
          <ResourceSelect
            title="提示词版本"
            items={lib.assets.filter((a) => a.kind === "prompt")}
            value={n.prompt_ref}
            onChange={(prompt_ref) => change({ prompt_ref })}
            empty="手动编辑"
          />
          {n.prompt_ref && (
            <p>模板会覆盖系统提示词，将下方用户提示词填入 {"{{input}}"}。</p>
          )}
        </>
      )}
      {["LOOP", "SUB_WORKFLOW", "PARALLEL"].includes(n.kind) && (
        <p>
          选择已发布的无审批流程。单入参直接传值，多入参传 JSON 对象。循环最多
          50 项，结果按输入顺序返回。
        </p>
      )}
      {n.kind === "HISTORY" && (
        <p>
          仅合并同一分析范围的证据，同记录不同版本会中止。只有历史需求、没有新材料时不重复提报。
        </p>
      )}
      {n.kind === "MATCH" && (
        <p>
          按公司、业务人员、账号与客户范围过滤，再匹配关键词。仅推荐已有商机，不写入
          COS。
        </p>
      )}
      {n.kind === "YUNKE" && (
        <p>
          输入授权证据页或上游 HTTP 返回的
          data。仅纳入指定范围的客户原话，缺失转写或来源冲突请查看 issues。
        </p>
      )}
      {["PPVVCC", "OPPORTUNITY", "GAP", "PLAN", "RECHECK"].includes(n.kind) && (
        <p>基于规则生成待核查建议。不会写入 COS 或向 ATL 派发任务。</p>
      )}
      {Object.entries(fields).map(([k, [title, , opts]]) => {
        if (k === "system" && n.prompt_ref) return null;
        if (["child", "second", "kb"].includes(k))
          return (
            <ResourceSelect
              key={k}
              title={title}
              items={
                k === "kb"
                  ? lib.assets.filter((a) => a.kind === "knowledge")
                  : lib.choices
              }
              value={n.config[k]}
              onChange={(v) => set(k, v)}
              empty={k === "kb" ? "选择知识库" : "选择子流程"}
            />
          );

        const editable = !opts && !["inputs", "endpoint", "limit"].includes(k);
        return (
          <div key={k}>
            <label>
              {title}
              {opts ? (
                <select
                  value={n.config[k]}
                  onChange={(e) => set(k, e.target.value)}
                >
                  {opts.map((v) => (
                    <option value={v} key={v}>
                      {options[v]}
                    </option>
                  ))}
                </select>
              ) : editable ? (
                <textarea
                  rows={k === "prompt" ? 5 : 2}
                  value={n.config[k]}
                  onChange={(e) => set(k, e.target.value)}
                />
              ) : (
                <input
                  value={n.config[k]}
                  onChange={(e) => set(k, e.target.value)}
                />
              )}
            </label>
            {editable && (
              <select
                className="sfRefs"
                aria-label={title + "引用上游变量"}
                value=""
                disabled={!refs.length}
                onChange={(e) => {
                  if (e.target.value) set(k, n.config[k] + e.target.value);
                }}
              >
                <option value="">
                  {refs.length ? "＋ 插入上游变量" : "请先连接上游节点"}
                </option>
                {refs.map((f, i) => (
                  <option value={f.value} key={i}>
                    {f.name}
                  </option>
                ))}
              </select>
            )}
          </div>
        );
      })}
      {["AI", "HTTP"].includes(n.kind) && (
        <>
          <label>
            外部调用失败重试次数
            <select
              value={n.retries || 0}
              onChange={(e) => change({ retries: +e.target.value })}
            >
              {[0, 1, 2, 3].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
          <label>
            重试耗尽后
            <select
              value={n.on_error || "stop"}
              onChange={(e) => change({ on_error: e.target.value })}
            >
              <option value="stop">停止并记录错误</option>
              <option value="fallback">返回兜底 JSON</option>
            </select>
          </label>
          {n.on_error === "fallback" && (
            <label>
              兜底输出（须含全部输出字段）
              <textarea
                rows="3"
                value={n.fallback || ""}
                onChange={(e) => change({ fallback: e.target.value })}
              />
            </label>
          )}
        </>
      )}
      {(n.kind !== "AGENT" || selected) && <h4>输出字段</h4>}
      <div className="sfOutputs">
        {out(n).map((k, i) => (
          <code key={i}>{k}</code>
        ))}
      </div>
      {ports(n.kind).map((p) => (
        <label key={p}>
          {label(n.kind, p)}前往
          <select
            value={
              flow.edges.find((e) => e.source === n.id && e.port === p)
                ?.target || ""
            }
            onChange={(e) => {
              const edges = flow.edges.filter(
                (x) => x.source !== n.id || x.port !== p,
              );
              if (e.target.value)
                edges.push({ source: n.id, port: p, target: e.target.value });
              patch({ edges });
            }}
          >
            <option value="">未连接</option>
            {flow.nodes
              .filter((x) => x !== n && x.kind !== "START")
              .map((x) => (
                <option key={x.id} value={x.id}>
                  {x.title} · {x.id}
                </option>
              ))}
          </select>
        </label>
      ))}
    </div>
  );
}

export default function FlowStudio({ api, fail, unsaved }) {
  const [lib, L] = useState(null),
    [book, B] = useState(null),
    [flow, F] = useState(null),
    [id, S] = useState("start"),
    [dirty, D] = useState(false),
    [notice, N] = useState(""),
    [run, R] = useState(null),
    [jobs, H] = useState(null),
    [pending, P] = useState(false),
    [comment, C] = useState(""),
    [launch, M] = useState(null);
  const dialog = useRef();
  useEffect(() => {
    unsaved.current = dirty;
    return () => {
      unsaved.current = false;
    };
  }, [dirty]);
  const reg = lib?.registry;
  const reload = async () => L(await api("flows"));
  useEffect(() => {
    reload().catch((e) =>
      fail(
        e.message === "Not Found"
          ? new Error("工作流管理需要新版接口，请重启 FastAPI 和 Worker。")
          : e,
      ),
    );
  }, []);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  useEffect(() => {
    if (!jobs || run) return;
    let active = true;
    const id = setInterval(
      () =>
        api("flow-jobs")
          .then((v) => {
            if (active) H(v);
          })
          .catch(fail),
      4000,
    );
    return () => {
      active = false;
      clearInterval(id);
    };
  }, [!!jobs, !!run]);
  const busy = ["QUEUED", "RUNNING"].includes(run?.status);
  useEffect(() => {
    if (pending || (!busy && run?.status !== "WAITING")) return;
    let active = true;
    const timer = setTimeout(
      () =>
        api("flow-jobs/" + run.id)
          .then((v) => {
            if (active) {
              R(v);
              if (v.status !== run.status)
                S(v.pending?.node || v.trace.at(-1)?.node || "start");
            }
          })
          .catch((e) => {
            if (active) {
              fail(e);
              R({ ...run });
            }
          }),
      busy ? 750 : 3500,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [run, pending]);
  async function act(fn) {
    if (pending) return;
    P(true);
    N("");
    try {
      await fn();
    } catch (e) {
      N(e.message);
      if (!flow && !run) fail(e);
    } finally {
      P(false);
    }
  }
  function edit(b) {
    B(b);
    F(b.draft.flow);
    D(false);
    S("start");
    R(null);
    H(null);
  }
  function patch(part) {
    F({ ...flow, ...part });
    N("");
    D(true);
  }
  function add(k, point) {
    if (flow.nodes.length >= 40) {
      N("单个流程最多 40 个节点");
      return;
    }
    const key = "n_" + crypto.randomUUID().slice(0, 8);
    const a = flow.nodes.find((n) => n.id === id) || flow.nodes[0];
    let x = point?.x ?? a.x + 280,
      y = point?.y ?? a.y;
    while (
      flow.nodes.some((n) => Math.abs(n.x - x) < 215 && Math.abs(n.y - y) < 98)
    )
      y += 130;
    patch({ nodes: [...flow.nodes, node(reg, k, key, x, y)] });
    S(key);
  }
  async function save(action) {
    const data = await api("flows/" + book.id + "/" + action, {
      flow,
      revision: book.draft.revision,
    });
    if (action !== "validate") {
      edit(data);
      await reload();
    }
    N(
      action === "publish"
        ? "已发布 V" + data.history[0].version
        : action === "validate"
          ? "校验通过，可试运行或发布"
          : "草稿已保存",
    );
  }
  async function launchForm(version) {
    const f = version ? book.history[0].flow : flow;
    if (!version) await save("validate");
    const keys = split(f.nodes.find((n) => n.kind === "START").config.inputs);
    M({
      version,
      flow: f,
      inputs: Object.fromEntries(
        keys.map((k) => [
          k,
          k === "industry"
            ? "制造业、物流"
            : k === "evidence_page"
              ? examplePage
              : "",
        ]),
      ),
      external: false,
      suite: "",
      request_id: crypto.randomUUID(),
    });
    dialog.current.showModal();
  }
  function showRun(v) {
    R(v);
    C("");
    S(v.pending?.node || v.trace.at(-1)?.node || "start");
  }
  function back() {
    if (run) {
      R(null);
      S("start");
      return;
    }
    if (dirty && !confirm("放弃未保存的编辑？")) return;
    D(false);
    F(null);
    B(null);
    H(null);
    N("");
    reload().catch(fail);
  }
  if (lib && (!lib.agents || !lib.assets))
    return (
      <div className="empty">
        当前 API 版本较旧，请重启 FastAPI 和 Worker
        后刷新，加载工作流扩展和资源。
      </div>
    );
  if (!lib) return <div className="empty">正在读取工作流…</div>;
  if (!flow && !run)
    return (
      <main className="sfHome" inert={pending}>
        <div className="row">
          <div>
            <h2>{jobs ? "工作流运行记录" : "工作流管理"}</h2>
            <p>
              {jobs
                ? "全部进行中任务和最近 100 次结束记录 · 点击处理审批"
                : "从空白画布开始，或使用企业线索模板体验审批与分支。"}
            </p>
          </div>
          <div className="buttons">
            {jobs ? (
              <button className="outline" onClick={back}>
                返回工作流
              </button>
            ) : (
              <>
                <button
                  className="outline"
                  onClick={() => act(async () => H(await api("flow-jobs")))}
                >
                  <History />
                  运行记录
                </button>
                {Object.keys(templates).map((t) => (
                  <button
                    disabled={pending}
                    className={t !== "blank" ? "outline" : "primary"}
                    key={t}
                    onClick={() =>
                      act(async () => {
                        edit(
                          await api("flows/new/draft", {
                            flow: preset(reg, t),
                          }),
                        );
                        await reload();
                      })
                    }
                  >
                    <Plus />
                    {templates[t]}
                  </button>
                ))}
              </>
            )}
          </div>
        </div>
        {jobs ? (
          <div className="sfList">
            {jobs.length === 0 && <p>暂无运行记录</p>}
            {jobs.map((j) => (
              <button
                key={j.id}
                onClick={() =>
                  act(async () => showRun(await api("flow-jobs/" + j.id)))
                }
              >
                <strong>{j.title}</strong>
                <span>{j.version ? "V" + j.version : "草稿"}</span>
                <span>{new Date(j.created).toLocaleString()}</span>
                <b>{statuses[j.status]}</b>
                <ArrowRight />
              </button>
            ))}
          </div>
        ) : (
          <div className="sfGrid">
            {lib.flows.map((f) => (
              <button
                key={f.id}
                onClick={() =>
                  act(async () => edit(await api("flows/" + f.id)))
                }
              >
                <Workflow />
                <strong>{f.title}</strong>
                <span>
                  {f.count} 个节点 ·{" "}
                  {f.version ? "已发布 V" + f.version : "草稿"}
                </span>
                <small>{new Date(f.updated).toLocaleString()}</small>
              </button>
            ))}
            {!lib.flows.length && (
              <p>暂无自定义流程。原企业线索发现流程可在「线索编排」中查看。</p>
            )}
          </div>
        )}
      </main>
    );
  const current = run?.flow || flow,
    n = current.nodes.find((x) => x.id === id) || current.nodes[0],
    event = run?.trace.find((x) => x.node === n.id);
  return (
    <main className="sfEditor">
      <div className="sfBar" inert={pending}>
        <button className="outline" onClick={back} disabled={pending}>
          <ChevronLeft />
          返回
        </button>
        {run ? (
          <>
            <h3>{current.title}</h3>
            <b>{statuses[run.status]}</b>
            <span>
              {run.external ? "真实调用" : "离线模拟"} ·{" "}
              {run.version ? "V" + run.version : "草稿"}
            </span>
          </>
        ) : (
          <>
            <input
              aria-label="工作流名称"
              value={flow.title}
              maxLength={100}
              onChange={(e) => patch({ title: e.target.value })}
            />
            <small>{dirty ? "未保存" : "草稿"}</small>
            <select
              aria-label="版本记录"
              value=""
              onChange={(e) => {
                const v = book.history.find(
                  (h) => h.version === +e.target.value,
                );
                if (v && (!dirty || confirm("放弃当前修改？"))) {
                  patch(v.flow);
                  S("start");
                }
              }}
            >
              <option value="">版本记录</option>
              {book.history.map((v) => (
                <option key={v.version} value={v.version}>
                  载入 V{v.version} 为草稿
                </option>
              ))}
            </select>
            <button
              className="outline"
              disabled={pending}
              onClick={() => act(() => save("draft"))}
            >
              <Save />
              保存草稿
            </button>
            <button
              className="outline"
              disabled={pending}
              onClick={() => act(() => save("validate"))}
            >
              校验
            </button>
            <button
              className="outline"
              disabled={pending}
              onClick={() => {
                if (confirm("保存当前画布并发布为新版本？"))
                  act(() => save("publish"));
              }}
            >
              <UploadCloud />
              发布
            </button>
            {book.history.length > 0 && (
              <button
                className="outline"
                disabled={pending}
                onClick={() => act(() => launchForm(book.history[0].version))}
              >
                运行 V{book.history[0].version}
              </button>
            )}
            <button
              className="primary"
              disabled={pending}
              onClick={() => act(() => launchForm(0))}
            >
              <Play />
              试运行
            </button>
          </>
        )}
      </div>
      <div className="sfBody" inert={pending}>
        <section className="sfRail">
          <h3>{run ? "执行轨迹" : "节点库"}</h3>
          {run
            ? run.trace.map((e, i) => (
                <button key={i} onClick={() => S(e.node)}>
                  {i + 1}. {e.title}
                  <small>{e.ms} ms</small>
                </button>
              ))
            : Object.entries(reg)
                .filter(([k]) => k !== "START")
                .map(([k, v]) => {
                  const Icon = icons[k] || Workflow;
                  return (
                    <React.Fragment key={k}>
                      {["END", "KNOWLEDGE", "HISTORY"].includes(k) && (
                        <h4>
                          {
                            {
                              END: "基础与调用",
                              KNOWLEDGE: "检索与编排",
                              HISTORY: "COS 业务",
                            }[k]
                          }
                        </h4>
                      )}
                      <button
                        className={k}
                        key={k}
                        draggable
                        onDragStart={(e) =>
                          e.dataTransfer.setData("application/studio", k)
                        }
                        onClick={() => add(k)}
                      >
                        <Icon />
                        {v.title}
                        <GripVertical />
                      </button>
                    </React.Fragment>
                  );
                })}
          {run?.pending && (
            <button onClick={() => S(run.pending.node)}>待审批</button>
          )}
          <p>
            {run
              ? "点击步骤查看实际参数与返回值。"
              : "点击或拖入节点。拖动圆点连线，或在右侧选择下一步。选择连线可以删除。"}
          </p>
        </section>
        <ReactFlowProvider>
          <Board
            flow={current}
            active={n.id}
            choose={S}
            patch={patch}
            add={add}
            run={run}
            agents={lib.agents}
          />
        </ReactFlowProvider>
        <section className="sfSide">
          {run ? (
            <div className="sfConfig">
              {run.pending && (
                <>
                  <h3>人工审批</h3>
                  <p>{run.pending.question}</p>
                  <textarea
                    placeholder="审批意见"
                    value={comment}
                    onChange={(e) => C(e.target.value)}
                  />
                  <div className="buttons">
                    {[false, true].map((a) => (
                      <button
                        key={String(a)}
                        className={a ? "primary" : "outline"}
                        disabled={pending}
                        onClick={() =>
                          act(async () =>
                            showRun(
                              await api("flow-jobs/" + run.id + "/approve", {
                                approved: a,
                                node: run.pending.node,
                                comment,
                              }),
                            ),
                          )
                        }
                      >
                        {a ? "通过" : "拒绝"}
                      </button>
                    ))}
                  </div>
                </>
              )}
              {run.status === "COMPLETED" && (
                <>
                  <h3>最终结果</h3>
                  <Json value={run.result} />
                </>
              )}
              <h4>{n.title} · 输入</h4>
              <Json
                value={
                  n.kind === "START"
                    ? run.inputs
                    : run.pending?.node === n.id
                      ? { question: run.pending.question }
                      : event?.params
                }
              />
              <h4>输出</h4>
              {run.pending?.node === n.id ? (
                <p>等待审批决定</p>
              ) : (
                <Json value={event?.output} />
              )}
              {event?.error && <p>{event.error}</p>}
            </div>
          ) : (
            <Config
              {...{ flow, n, reg, patch, choose: S, agents: lib.agents, lib }}
            />
          )}
        </section>
      </div>
      <footer role="status">
        {notice ||
          run?.error ||
          (run
            ? statuses[run.status] + " · " + run.id
            : current.nodes.length +
              " 个节点 · " +
              current.edges.length +
              " 条连线 · 修改后请保存草稿")}
      </footer>
      <dialog ref={dialog} className="nodePicker sfLaunch">
        {launch && (
          <div inert={pending}>
            <div className="row">
              <h2>
                {launch.version ? "运行 V" + launch.version : "试运行当前草稿"}
              </h2>
              <button onClick={() => dialog.current.close()}>
                <X />
              </button>
            </div>
            {!!launch.version &&
              !launch.flow.nodes.some((x) => x.kind === "APPROVAL") && (
                <ResourceSelect
                  title="运行方式"
                  items={lib.assets.filter((a) => a.kind === "suite")}
                  value={launch.suite}
                  onChange={(suite) => M({ ...launch, suite })}
                  empty="单条运行 · 或选择评测集"
                />
              )}
            {launch.suite && (
              <p>
                逐条运行评测集。启用真实调用会按样本分别计费。此页显示最后一个样本，全部结果见资源与评测。
              </p>
            )}
            {!launch.suite &&
              Object.entries(launch.inputs).map(([k, v]) => (
                <label key={k}>
                  {k}
                  <textarea
                    value={v}
                    onChange={(e) =>
                      M({
                        ...launch,
                        inputs: { ...launch.inputs, [k]: e.target.value },
                      })
                    }
                  />
                </label>
              ))}
            {launch.flow.nodes.some((x) =>
              ["AI", "HTTP", "LOOP", "PARALLEL", "SUB_WORKFLOW"].includes(
                x.kind,
              ),
            ) && (
              <label>
                <input
                  type="checkbox"
                  checked={launch.external}
                  onChange={(e) => M({ ...launch, external: e.target.checked })}
                />{" "}
                真实调用模型及 HTTP，输入会发往配置的服务，可能产生费用
              </label>
            )}
            <p>
              默认使用离线样本。运行快照与审批意见会保存至本地配置的业务库。
            </p>
            {notice && <p>{notice}</p>}
            <button
              className="primary"
              disabled={
                pending ||
                (!launch.suite &&
                  Object.values(launch.inputs).some((v) => !v.trim()))
              }
              onClick={() =>
                act(async () => {
                  const data = await api("flow-runs/" + book.id, {
                    request_id: launch.request_id,
                    version: launch.version,
                    flow: launch.version ? undefined : flow,
                    inputs: launch.suite ? {} : launch.inputs,
                    suite: launch.suite,
                    external: launch.external,
                  });
                  dialog.current.close();
                  showRun(data);
                })
              }
            >
              开始运行
            </button>
          </div>
        )}
      </dialog>
    </main>
  );
}
