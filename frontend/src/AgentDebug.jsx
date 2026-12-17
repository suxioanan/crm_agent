import React, { useState, useEffect, useRef } from "react";
import {
  ReactFlow,
  BaseEdge,
  Background,
  Controls,
  MarkerType,
  ReactFlowProvider,
  useReactFlow,
} from "@xyflow/react";
import {
  Play,
  Plus,
  ChevronLeft,
  ChevronRight,
  Pause,
  RefreshCw,
  Workflow,
} from "lucide-react";
import RoleProfiles from "./RoleProfiles";
import SchemaForm, { seed } from "./SchemaForm";
import "./agentDebug.css";
import { ReviewPanels, Rubric } from "./ReviewPanels";

const statuses = {
  QUEUED: "等待 Worker",
  RUNNING: "运行中",
  WAITING: "等待操作",
  COMPLETED: "已完成",
  EXPIRED: "已过期",
  FAILED: "失败",
};
const pretty = (x) => JSON.stringify(x, null, 2);
const active = (r) => ["QUEUED", "RUNNING"].includes(r?.status);
function Json({ data }) {
  return <pre>{pretty(data) ?? "暂无数据"}</pre>;
}

// 按 Agent 声明的节点顺序折行，跨行回路沿画布外侧返回。
function orderedPath(a, b, index, conditional) {
  const x = a.x + 107,
    y = a.y + 49,
    X = b.x + 107,
    Y = b.y + 49;
  if (a === b)
    return [
      [x + 55, y - 49],
      [x + 55, y - 74],
      [x - 55, y - 74],
      [x - 55, y - 49],
    ];
  if (y === Y && Math.abs(x - X) < 320 && (b.i > a.i || !conditional)) {
    const dir = Math.sign(X - x);
    return [
      [x + 107 * dir, y],
      [X - 107 * dir, Y],
    ];
  }
  if (Y > y && Y - y < 200) {
    if (x === X)
      return [
        [x, y + 49],
        [X, Y - 49],
      ];
    const offset = Math.sign(X - x) * (conditional ? 60 : 32),
      mid = (y + Y) / 2 + (conditional ? 0 : 23);
    return [
      [x + offset, y + 49],
      [x + offset, mid],
      [X - offset, mid],
      [X - offset, Y - 49],
    ];
  }
  const side = index % 2 === 0 ? -1 : 1;
  const lane = side === 1 ? 854 + (index % 4) * 8 : -34 - (index % 4) * 8;
  const dir = Y >= y ? 1 : -1,
    gap = dir * (conditional ? 72 + (index % 3) * 12 : 64);
  return [
    [x + side * 34, y + dir * 49],
    [x + side * 34, y + gap],
    [lane, y + gap],
    [lane, Y - gap],
    [X + side * 34, Y - gap],
    [X + side * 34, Y - dir * 49],
  ];
}

// 优先在线段中间标注，密集回路沿线寻找不遮挡节点和其他标签的位置。
function placeLabel(points, label, occupied) {
  const w = Array.from(label).reduce(
    (sum, c) => sum + (c.charCodeAt(0) > 127 ? 14 : 9),
    14,
  );
  const candidates = [];
  for (let i = 1; i < points.length; i++) {
    const [x, y] = points[i - 1],
      [X, Y] = points[i];
    const length = Math.hypot(X - x, Y - y);
    if (!length) continue;
    for (const t of [0.5, 0.3, 0.7, 0.15, 0.85, 0.08, 0.92]) {
      const cx = x + (X - x) * t,
        cy = y + (Y - y) * t;
      const box = { x: cx - w / 2, y: cy - 13, w, h: 26 };
      const overlap = occupied.some(
        (r) =>
          box.x < r.x + r.w + 4 &&
          box.x + w + 4 > r.x &&
          box.y < r.y + r.h + 3 &&
          box.y + 29 > r.y,
      );
      const fits = length * Math.min(t, 1 - t) * 2 >= (x === X ? 48 : w + 4);
      candidates.push({
        cx,
        cy,
        box,
        rank:
          (overlap ? 100 : 0) + (fits ? 0 : 10) + Math.abs(t - 0.5) + i / 100,
      });
    }
  }
  const best = candidates.sort((a, b) => a.rank - b.rank)[0];
  occupied.push(best.box);
  return { labelX: best.cx, labelY: best.cy };
}

function OrderedEdge({ data, style, markerEnd, ...props }) {
  return (
    <BaseEdge
      path={data.path}
      style={style}
      markerEnd={markerEnd}
      label={props.label}
      labelStyle={props.labelStyle}
      {...data.position}
      labelBgPadding={props.labelBgPadding}
      labelBgStyle={props.labelBgStyle}
      labelBgBorderRadius={5}
    />
  );
}
const edgeTypes = { ordered: OrderedEdge };
function MapView({ graph, trace, waiting, pick, current, finished }) {
  const { fitView } = useReactFlow();
  const ref = useRef(null);
  useEffect(() => {
    const ro = new ResizeObserver(() =>
      fitView({ padding: 0.22, maxZoom: 1.2 }),
    );
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, [fitView, graph.nodes.length]);
  // 按离入口的最短距离分层，循环回边不参与重复排层。
  const depth = new Map([["__start__", -1]]),
    queue = ["__start__"];
  for (const id of queue)
    for (const e of graph.edges)
      if (e.source === id && !depth.has(e.target)) {
        depth.set(e.target, depth.get(id) + 1);
        queue.push(e.target);
      }
  const levels = {};
  for (const node of graph.nodes)
    (levels[depth.get(node.id) ?? 0] ??= []).push(node.id);
  const ordered = graph.nodes.every((n) => Number.isInteger(n.order));
  const positions = new Map(
    graph.nodes.map((n) => {
      const row = Math.floor(n.order / 3),
        column = row % 2 === 0 ? n.order % 3 : 2 - (n.order % 3);
      return [n.id, { x: column * 304, y: row * 176, i: n.order }];
    }),
  );
  const nodes = graph.nodes.map((n) => {
    const y = depth.get(n.id) ?? 0,
      row = levels[y],
      x = row.indexOf(n.id) - (row.length - 1) / 2;
    const steps = trace.filter((t) => t.node === n.id),
      last = steps.at(-1);
    const paused = waiting.some((w) => w.node === n.id);
    return {
      id: n.id,
      position: ordered ? positions.get(n.id) : { x: x * 286, y: y * 158 },
      className:
        "ag-block " +
        (paused ? "pause" : last?.error ? "failed" : last ? "done" : "") +
        (current === n.id ? " picked" : ""),
      data: {
        label: (
          <>
            <strong>{n.title}</strong>
            <code>
              {ordered ? String(n.order + 1).padStart(2, "0") + " · " : ""}
              {n.id}
            </code>
            <small>
              {paused
                ? "等待操作"
                : last?.error
                  ? "执行失败"
                  : last?.interrupts?.length
                    ? "已暂停"
                    : last
                      ? steps.length + " 次 · " + last.ms + " ms"
                      : finished
                        ? "未经过"
                        : "待执行"}
            </small>
          </>
        ),
      },
    };
  });
  const occupied = Array.from(positions.values(), (p) => ({
    ...p,
    w: 214,
    h: 98,
  }));
  const edges = graph.edges
    .filter((e) => e.source !== "__start__" && e.target !== "__end__")
    .map((e, i) => {
      const hit = trace.some(
        (s, j) =>
          s.node === e.source &&
          !s.interrupts?.length &&
          !s.error &&
          (trace[j + 1]?.checkpoint?.next?.includes(e.target) ||
            waiting.some((w) => j === trace.length - 1 && w.node === e.target)),
      );
      const color = hit ? "#078273" : e.conditional ? "#8354b0" : "#869eb6";
      const points =
        ordered &&
        orderedPath(
          positions.get(e.source),
          positions.get(e.target),
          i,
          e.conditional,
        );
      const label = e.conditional ? e.label : undefined;
      return {
        id: "e" + i,
        zIndex: label ? 1 : 0,
        source: e.source,
        target: e.target,
        type: ordered ? "ordered" : "smoothstep",
        data: ordered
          ? {
              path: "M" + points.map(([x, y]) => x + " " + y).join(" L"),
              position: label ? placeLabel(points, label, occupied) : undefined,
            }
          : undefined,
        label,
        labelStyle: { fill: color, fontSize: 14, fontWeight: 600 },
        labelBgStyle: {
          fill: hit ? "#e5faf5" : "#faf6ff",
          stroke: hit ? "#8bdacb" : "#dcc7f6",
        },
        labelBgPadding: [5, 3],
        labelBgBorderRadius: 5,
        style: {
          stroke: color,
          strokeWidth: 2,
          strokeDasharray: !hit && e.conditional ? "5 4" : undefined,
        },
        markerEnd: { type: MarkerType.ArrowClosed, color },
      };
    });
  return (
    <div ref={ref} className={ordered ? "pp-map ag-ordered" : "pp-map"}>
      <ReactFlow
        edgeTypes={edgeTypes}
        nodes={nodes}
        edges={edges}
        nodesConnectable={false}
        nodesDraggable={false}
        elementsSelectable={false}
        minZoom={0.1}
        fitView
        fitViewOptions={{ padding: 0.22, maxZoom: 1.2 }}
        onNodeClick={(_, n) => pick(n.id)}
      >
        <Background gap={18} color="#c8d5e3" />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

function Reply({ run, submit, busy }) {
  const [answers, set] = useState(() =>
    Object.fromEntries(
      run.pending.map((x) => [x.id, seed(x.schema || { type: "string" })]),
    ),
  );
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit({ answers, token: run.token });
      }}
    >
      {run.pending.map((p) => (
        <div key={p.id} className="pp-act">
          <h3>等待操作 · {p.node}</h3>
          {typeof p.value === "string" ? (
            <p>{p.value}</p>
          ) : run.graph.rubric && p.value?.title ? (
            <ReviewPanels
              value={p.value}
              run={run}
              chooseContact={
                p.node === "verify_primary"
                  ? (person) =>
                      set((prev) => ({
                        ...prev,
                        [p.id]: {
                          contact: person.id,
                          name: person.name,
                          basis: "",
                        },
                      }))
                  : undefined
              }
            />
          ) : (
            <Json data={p.value} />
          )}
          {p.schema?.["x-exit"] && run.pending.length === 1 && (
            <button
              type="button"
              className="ag-exit"
              disabled={busy || !run.compatible}
              onClick={() =>
                submit({
                  answers: { [p.id]: { action: p.schema["x-exit"] } },
                  token: run.token,
                })
              }
            >
              {p.schema["x-exit"]}（不提交本页填写内容）
            </button>
          )}
          <SchemaForm
            schema={p.schema || { type: "string" }}
            value={answers[p.id]}
            onChange={(val) => set({ ...answers, [p.id]: val })}
          />
        </div>
      ))}
      <button className="pp-go" disabled={busy || !run.compatible}>
        提交并继续
      </button>
    </form>
  );
}

export default function AgentDebug({ api, code, back }) {
  const path = "debug-agents/" + code,
    root = path + "/runs";
  const [meta, M] = useState(),
    [run, R] = useState(null),
    [rows, L] = useState([]),
    [inputs, I] = useState(),
    [selected, S] = useState(""),
    [tab, T] = useState(0),
    [error, E] = useState(""),
    [busy, U] = useState(false),
    [frame, F] = useState(null),
    [playing, B] = useState(false),
    [draft, D] = useState(0);
  const epoch = useRef(0),
    req = useRef(null);
  const trace = run?.trace || [],
    live = frame === null,
    shown = live ? trace : trace.slice(0, frame),
    waiting = live && run?.status === "WAITING" ? run.pending : [];
  const graph = run?.graph || meta?.graph;
  function focus(r) {
    B(false);
    F(null);
    T(0);
    S(r?.pending?.[0]?.node || r?.trace.at(-1)?.node || "");
  }
  function fresh() {
    ++epoch.current;
    R(null);
    focus();
    I(seed(meta.graph.inputs, meta.graph.sample));
    E("");
    D((n) => n + 1);
    req.current = null;
  }
  async function open(id) {
    const token = ++epoch.current;
    U(true);
    E("");
    try {
      const [r, history] = await Promise.all([api(root + "/" + id), api(root)]);
      if (token !== epoch.current) return;
      R(r);
      L(history);
      focus(r);
    } catch (e) {
      E(e.message);
    } finally {
      if (epoch.current === token) U(false);
    }
  }
  useEffect(() => {
    const token = ++epoch.current;
    Promise.all([api(path), api(root)])
      .then(([m, h]) => {
        if (token === epoch.current) {
          M(m);
          L(h);
          I(seed(m.graph.inputs, m.graph.sample));
        }
      })
      .catch((e) => E(e.message));
    return () => {
      ++epoch.current;
    };
  }, [path]);
  useEffect(() => {
    if (!active(run) || busy) return;
    let stopped = false;
    const token = epoch.current;
    const timer = setInterval(async () => {
      if (stopped || document.hidden) return;
      stopped = true;
      try {
        const r = await api(root + "/" + run.id);
        if (epoch.current !== token) return;
        R(r);
        if (!active(r)) {
          focus(r);
          L(await api(root));
        }
      } catch (e) {
        E(e.message);
      } finally {
        stopped = false;
      }
    }, 950);
    return () => {
      clearInterval(timer);
      stopped = true;
    };
  }, [run, busy]);
  async function submit(body) {
    if (busy) return;
    E("");
    U(true);
    try {
      let url = root;
      if (body) url += "/" + run.id + "/resume";
      else {
        const key = pretty(inputs);
        if (req.current?.key !== key)
          req.current = { key, id: crypto.randomUUID() };
        body = { inputs, revision: meta.revision, request_id: req.current.id };
      }
      const result = await api(url, body);
      await open(result.id);
    } catch (e) {
      E(e.message);
      U(false);
    }
  }
  function jump(n) {
    F(n);
    S(trace[n - 1]?.node || "");
    T(1);
  }
  useEffect(() => {
    if (!playing) return;
    if (frame >= trace.length) {
      B(false);
      return;
    }
    const timer = setTimeout(() => jump(frame + 1), 1200);
    return () => clearTimeout(timer);
  }, [playing, frame]);
  if (!meta)
    return (
      <div className="empty">
        {back}
        {error || "读取 Agent 定义…"}
      </div>
    );
  const node = graph.nodes.find((n) => n.id === selected) || graph.nodes[0],
    step = shown.findLast((x) => x.node === node?.id);
  const calls = shown.flatMap((s) => s.calls || []);
  return (
    <div className={graph.rubric ? "pp ag cos-ag" : "pp ag"}>
      <div className="pp-toolbar">
        {back}
        <div>
          <h2>
            {meta.title}
            <span>StateGraph · V{run?.version ?? meta.version}</span>
          </h2>
          <p>
            {code}　/　{meta.category}
          </p>
        </div>
        <div className="pp-controls">
          {code === "ppvvcc" && run?.inputs?.opportunity?.id && (
            <CycleHistory
              key={run.id}
              op={run.inputs.opportunity.id}
              api={api}
              openRun={open}
            />
          )}
          {code === "ppvvcc" && <RoleProfiles api={api} openRun={open} />}
          <select
            aria-label="调试记录"
            disabled={busy}
            value={run?.id || ""}
            onChange={(e) => (e.target.value ? open(e.target.value) : fresh())}
          >
            <option value="">历史调试 · 最近 100 次</option>
            {rows.map((r) => (
              <option key={r.id} value={r.id}>
                {statuses[r.status]} · V{r.version} ·{" "}
                {new Date(r.created).toLocaleString("zh-CN")} · {r.id.slice(-5)}
              </option>
            ))}
          </select>
          <button
            title="刷新"
            disabled={busy}
            onClick={() =>
              run
                ? open(run.id)
                : api(root)
                    .then(L)
                    .catch((e) => E(e.message))
            }
          >
            <RefreshCw />
          </button>
          <button className="pp-go" disabled={busy} onClick={fresh}>
            <Plus />
            新建调试
          </button>
        </div>
      </div>
      <div className="pp-layout">
        <div className="pp-left">
          <div className="pp-head">
            <strong>
              <Workflow />
              执行图
            </strong>
            <span>{statuses[run?.status] || "准备运行"}</span>
            <small>
              {graph.nodes.length} 个节点 · {calls.length} 次模型调用
            </small>
          </div>
          <ReactFlowProvider>
            <MapView
              finished={live && run?.status === "COMPLETED"}
              graph={graph}
              trace={shown}
              waiting={waiting}
              current={node?.id}
              pick={(id) => {
                B(false);
                S(id);
                T(1);
              }}
            />
          </ReactFlowProvider>
          <div className="pp-line">
            <span>● 已执行</span>
            <span>● 等待操作</span>
            <span>┄ 条件分支</span>
          </div>
          {run ? (
            <div className="pp-player">
              <button
                disabled={!shown.length}
                onClick={() => {
                  B(false);
                  jump(shown.length - 1);
                }}
              >
                <ChevronLeft />
              </button>
              <button
                disabled={!trace.length || active(run)}
                onClick={() => {
                  if (live || frame === trace.length) jump(0);
                  B(!playing);
                }}
              >
                {playing ? <Pause /> : <Play />}回放
              </button>
              <button
                disabled={shown.length === trace.length}
                onClick={() => {
                  B(false);
                  jump(shown.length + 1);
                }}
              >
                <ChevronRight />
              </button>
              <input
                type="range"
                min="0"
                max={trace.length}
                value={shown.length}
                onChange={(e) => {
                  B(false);
                  jump(Number(e.target.value));
                }}
              />
              {shown.length}/{trace.length}
              <button onClick={() => focus(run)}>最新进度</button>
            </div>
          ) : (
            <div className="pp-hint">{meta.description}</div>
          )}
        </div>
        <div className="pp-right">
          <div className="pp-tabs">
            {[
              run ? "运行结果" : "调试输入",
              "节点数据",
              "状态",
              "Prompt",
              "源码",
            ].map((name, i) => (
              <button
                key={name}
                className={tab === i ? "on" : ""}
                onClick={() => T(i)}
              >
                {name}
              </button>
            ))}
          </div>
          <div className="pp-body" key={draft + "-" + (run?.id || "draft")}>
            {error && (
              <div role="alert" className="pp-warn">
                {error}
              </div>
            )}
            {run && !run.compatible && (
              <p className="pp-warn">
                历史版本与当前代码不一致，仅可查看记录。
              </p>
            )}
            {!live && (
              <button className="pp-warn" onClick={() => focus(run)}>
                回放中 · 返回最新进度
              </button>
            )}
            <div hidden={tab !== 0 || !live}>
              {!run ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    submit();
                  }}
                >
                  <h3>本轮输入</h3>
                  {graph.examples?.length > 0 && (
                    <label>
                      载入模拟案例（会替换输入）
                      <select
                        value=""
                        onChange={(e) => {
                          if (e.target.value) {
                            I(graph.examples[Number(e.target.value) - 1]);
                            D((x) => x + 1);
                            E("");
                          }
                        }}
                      >
                        <option value="">
                          选择案例，或直接录入实际业务数据
                        </option>
                        {graph.examples.map((v, i) => (
                          <option key={i} value={i + 1}>
                            {v.input?.opportunity?.name
                              ? v.input.opportunity.name + " · " + v.operation
                              : v.opportunity?.name || "案例 " + (i + 1)}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <Rubric scale={graph.rubric} />
                  {meta.uses_model && (
                    <p>
                      {meta.model
                        ? "将调用 " + meta.model + " 生成建议，可能产生费用。"
                        : meta.requires_model
                          ? "请先在 API 和 Worker 启用模型。"
                          : "模型未启用，使用离线规则。"}
                    </p>
                  )}
                  <SchemaForm
                    schema={graph.inputs}
                    value={inputs}
                    onChange={I}
                  />
                  <button
                    className="pp-go"
                    disabled={busy || (meta.requires_model && !meta.model)}
                  >
                    <Play />
                    开始调试
                  </button>
                  <details>
                    <summary>输入 / 输出 Schema</summary>
                    <Json
                      data={{ input: graph.inputs, output: graph.outputs }}
                    />
                  </details>
                </form>
              ) : (
                <>
                  <h3>{statuses[run.status]}</h3>
                  {run.status === "QUEUED" && <p>请确认 Worker 已启动。</p>}
                  {run.error && <div className="pp-warn">{run.error}</div>}
                  {run.status === "WAITING" && (
                    <Reply
                      key={run.token}
                      run={run}
                      submit={submit}
                      busy={busy}
                    />
                  )}
                  {run.status === "COMPLETED" && (
                    <div className="pp-result">
                      <b>最终输出</b>
                      {graph.rubric && run.result?.result?.analysis ? (
                        <ReviewPanels
                          value={{
                            ...run.result.result.analysis,
                            title:
                              run.result.result.status === "draft"
                                ? "未确认的草稿"
                                : "本轮已确认",
                            audit: run.result.result.audit,
                            verification: run.result.result.verification,
                            delta: run.result.result.delta,
                            total: run.result.result.total,
                            gaps:
                              run.result.result.status === "draft"
                                ? run.result.result.analysis.gaps
                                : run.result.result.gaps,
                          }}
                          run={run}
                        />
                      ) : null}
                      <Json data={run.result} />
                    </div>
                  )}
                  <details>
                    <summary>原始输入</summary>
                    <Json data={run.inputs} />
                  </details>
                  <h4>执行记录</h4>
                  {trace.map((s, i) => (
                    <button
                      className="ag-step"
                      key={i}
                      onClick={() => {
                        B(false);
                        jump(i + 1);
                      }}
                    >
                      {i + 1} · {s.title}
                      <small>
                        {s.interrupts?.length ? "等待操作" : s.ms + " ms"}
                      </small>
                    </button>
                  ))}
                </>
              )}
            </div>
            {tab === 1 && (
              <>
                <h3>{node?.title}</h3>
                <code>{node?.id}</code>
                <p>{node?.description}</p>
                {step ? (
                  <>
                    <h4>输入</h4>
                    <Json data={step.params} />
                    <h4>输出增量</h4>
                    <Json data={step.output} />
                    {!!step.interrupts?.length && (
                      <Json data={step.interrupts} />
                    )}
                    {step.error && <div className="pp-warn">{step.error}</div>}
                  </>
                ) : (
                  <p>此节点尚无执行数据</p>
                )}
              </>
            )}
            {tab === 2 && (
              <>
                <h3>线程与检查点</h3>
                <code>{run?.id}</code>
                {live && run?.state && (
                  <>
                    <h4>最近保存的状态</h4>
                    <code>{run.checkpoint}</code>
                    <Json data={run.state} />
                  </>
                )}
                <h4>所选节点执行前的检查点</h4>
                <Json data={step?.checkpoint} />
                {live && (
                  <>
                    <h4>人工答复</h4>
                    <Json data={run?.decisions} />
                  </>
                )}
              </>
            )}
            {tab === 3 && (
              <>
                <h3>LangChain 模型调用</h3>
                {calls.length ? (
                  <Json data={calls} />
                ) : (
                  <p>当前进度暂无模型调用记录。</p>
                )}
              </>
            )}
            {tab === 4 && (
              <>
                <h3>{node?.title}</h3>
                <pre>{node?.source || "当前节点没有可读取的源码"}</pre>
                <h4>图定义</h4>
                <pre>{graph.source}</pre>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function CycleHistory({ op, api, openRun }) {
  const dialog = useRef(null);
  const [rows, setRows] = useState([]),
    [message, setMessage] = useState("");
  async function show() {
    dialog.current.showModal();
    setRows([]);
    setMessage("正在读取…");
    try {
      const list = await api("pp-cycles/" + op);
      setRows(list);
      setMessage(
        list.length
          ? "仅显示最近 100 个状态版本。打开调试可查看该轮最新进度。"
          : "尚无已确认记录。",
      );
    } catch (e) {
      setMessage(e.message);
    }
  }
  return (
    <>
      <button type="button" onClick={show}>
        周期记录
      </button>
      <dialog ref={dialog} className="profile-dialog">
        <header>
          <strong>本商机 · 已确认分析与执行进度</strong>
          <button onClick={() => dialog.current.close()}>关闭</button>
        </header>
        <p>{message}</p>
        {rows.map((r) => (
          <section className="cos-gap" key={r.revision}>
            <strong>
              #{r.revision}　{new Date(r.at).toLocaleString("zh-CN")}　{r.node}
            </strong>
            <button
              onClick={() => {
                dialog.current.close();
                openRun(r.job);
              }}
            >
              打开调试
            </button>
            <p>
              {Object.entries(r.scores)
                .map(([k, v]) => k + " " + (v ?? "空"))
                .join("　")}
            </p>
            {r.gaps.map((g) => (
              <p key={g.id}>
                {g.title} · {g.state === "closed" ? "已关闭" : "开放"} ·{" "}
                {g.plan ? "计划 V" + g.plan : "未建计划"} · {g.task || "未下发"}
              </p>
            ))}
          </section>
        ))}
      </dialog>
    </>
  );
}
