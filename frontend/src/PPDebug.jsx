import React, { useEffect, useState, useRef } from "react";
import {
  ReactFlow,
  Background,
  Controls,
  Handle,
  Position,
  BaseEdge,
  MarkerType,
  ReactFlowProvider,
  useReactFlow,
} from "@xyflow/react";
import {
  Play,
  Plus,
  ChevronLeft,
  ChevronRight,
  RefreshCw,
  Pause,
  FileText,
  BrainCircuit,
  ShieldCheck,
  Target,
  ClipboardList,
  UserCheck,
  Send,
  MessageSquareText,
  ScanSearch,
  ClipboardCheck,
  CheckCheck,
  Flag,
  Activity,
} from "lucide-react";
import "./pp.css";

const icons = [
  FileText,
  BrainCircuit,
  ShieldCheck,
  Target,
  ClipboardList,
  UserCheck,
  Send,
  MessageSquareText,
  ScanSearch,
  ClipboardCheck,
  CheckCheck,
  Flag,
];
const names = {
  QUEUED: "等待 Worker",
  RUNNING: "运行中",
  WAITING: "等待操作",
  COMPLETED: "已完成",
  FAILED: "运行失败",
  EXPIRED: "已过期",
};
const fields = {
  P1: "痛点",
  P2: "权力",
  V1: "构想",
  V2: "价值",
  C1: "控制",
  C2: "协作",
};

const clock = (x) => new Date(x).toLocaleString("zh-CN", { hour12: false });
const pretty = (x) => JSON.stringify(x, null, 2);
const apiRoot = "ppvvcc/runs";
const running = (r) => ["QUEUED", "RUNNING"].includes(r?.status);
function Block({ data: d }) {
  const Icon = icons[d.i];
  return (
    <div className={"pp-node " + d.status + (d.active ? " chosen" : "")}>
      <Handle type="target" position={Position.Left} />
      <Handle type="source" position={Position.Right} />
      <div>
        <Icon />
        <strong>{d.title}</strong>
        <small>{String(d.i + 1).padStart(2, "0")}</small>
      </div>
      <span>{d.info}</span>
    </div>
  );
}
const nodeTypes = { pp: Block };
const coords = (i) => ({
  x: (Math.floor(i / 3) % 2 ? 2 - (i % 3) : i % 3) * 278,
  y: Math.floor(i / 3) * 152,
});
function Link({ data, markerEnd, style }) {
  const { a, b, back, label } = data,
    x = a.x + 100,
    y = a.y + 43,
    X = b.x + 100,
    Y = b.y + 43;
  let path,
    lx = (x + X) / 2,
    ly = (y + Y) / 2;
  if (back === "gapfinish") {
    lx = x + 135;
    ly = Y - 68;
    path =
      "M" +
      (x + 100) +
      " " +
      y +
      " H" +
      lx +
      " V" +
      (Y + 66) +
      " H" +
      X +
      " V" +
      (Y + 43);
  } else if (back === "approvefinish") {
    lx = x - 135;
    ly = Y - 68;
    path = "M" + (x - 100) + " " + y + " H" + lx + " V" + Y + " H" + (X - 100);
  } else if (back === "acceptcollect") {
    ly += 16;
    path =
      "M" +
      (x - 45) +
      " " +
      (y - 43) +
      " V" +
      ly +
      " H" +
      (X + 45) +
      " V" +
      (Y + 43);
  } else if (back === "approveplan" || back === "verifycollect") {
    const dir = Math.sign(X - x);
    ly = y + 60;
    path =
      "M" +
      (x + dir * 45) +
      " " +
      (y + 43) +
      " V" +
      ly +
      " H" +
      (X - dir * 45) +
      " V" +
      (Y + 43);
  } else if (x === X) path = "M" + x + " " + (y + 43) + " V" + (Y - 43);
  else {
    let dir = Math.sign(X - x);
    path = "M" + (x + dir * 100) + " " + y + " H" + (X - dir * 100);
  }
  return (
    <>
      <BaseEdge path={path} style={style} markerEnd={markerEnd} />
      {label && (
        <g transform={"translate(" + lx + "," + ly + ")"}>
          <rect x="-23" y="-10" width="46" height="20" rx="5" fill="white" />
          <text
            textAnchor="middle"
            y="4"
            fill={style.stroke}
            fontSize="14"
            fontWeight="600"
          >
            {label}
          </text>
        </g>
      )}
    </>
  );
}
const edgeTypes = { pp: Link };
const routes = {
  gapfinish: "无差距",
  approvefinish: "停止",
  approveplan: "修订",
  approvedispatch: "确认",
  verifycollect: "补证",
  verifyaccept: "合格",
  acceptcollect: "退回",
  acceptclose: "通过",
};
function Diagram({ meta, steps, selected, choose, waiting, external }) {
  const { fitView } = useReactFlow();
  const ref = useRef(null);
  useEffect(() => {
    const ro = new ResizeObserver(() =>
      fitView({ padding: 0.23, maxZoom: 1.35 }),
    );
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, [fitView]);
  const nodes = meta.nodes.map((n, i) => {
    const done = steps.filter((s) => s.node === n.id),
      last = done.at(-1),
      pending = n.id === waiting;
    const status = pending
      ? "wait"
      : last?.error
        ? "bad"
        : last
          ? "done"
          : n.id === "assess"
            ? "ai"
            : "";
    const info = pending
      ? "暂停 · 等待操作"
      : last?.error
        ? "失败"
        : last
          ? (done.length > 1 ? done.length + " 次 · " : "✓ ") +
            last.ms +
            " ms" +
            (i === 1 ? (external ? " · 模型" : " · 离线") : "")
          : i === 1
            ? external
              ? "LangChain · 模型"
              : "离线量表 · 无模型"
            : ["approve", "collect", "accept"].includes(n.id)
              ? "interrupt · 人工介入"
              : n.id;
    return {
      id: n.id,
      position: coords(i),
      type: "pp",
      data: { ...n, i, status, active: n.id === selected, info },
    };
  });
  const seq = [...steps.map((s) => s.node), waiting];
  const edges = meta.edges.map((e) => {
    const key = e.source + e.target,
      hit = seq.some((v, i) => v === e.source && seq[i + 1] === e.target);
    const color = hit ? "#008878" : e.conditional ? "#8967bd" : "#8fa4b9";
    return {
      ...e,
      id: key,
      type: "pp",
      data: {
        a: nodes.find((n) => n.id === e.source).position,
        b: nodes.find((n) => n.id === e.target).position,
        back: key,
        label: routes[key],
      },
      style: {
        stroke: color,
        strokeWidth: hit ? 2.6 : 1.6,
        strokeDasharray: !hit && e.conditional ? "5 4" : undefined,
      },
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
    };
  });
  return (
    <div ref={ref} className="pp-map">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        onNodeClick={(_, n) => choose(n.id)}
        fitView
        fitViewOptions={{ padding: 0.23 }}
        minZoom={0.2}
        maxZoom={2}
      >
        <Background gap={18} size={1} color="#c8d5e3" />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

function Evidence({ items }) {
  return items.map((e) => (
    <div className="pp-quote" key={e.key}>
      <b>
        {e.key} · {e.author}
      </b>
      <small>{clock(e.at)}</small>
      <p>{e.quote}</p>
    </div>
  ));
}
function ReviewReport({ check, reply }) {
  if (!check?.checks || check.ref !== reply?.key) return null;
  const failed = check.checks.filter((x) => !x.passed),
    passed = check.checks.filter((x) => x.passed);
  const result = check.semantic?.analysis;
  return (
    <section className="pp-review" aria-live="polite">
      <div className="pp-verdict">
        <strong>
          {failed.length ? failed.length + " 项未通过" : "初检通过"}
        </strong>
        <small>
          {check.semantic?.analysis
            ? "LangChain + 规则"
            : check.semantic
              ? "语义分析不可用"
              : "离线规则"}
        </small>
      </div>
      <Evidence items={[reply]} />
      {result && (
        <div className="pp-meaning">
          <b>
            {failed.some((x) => x.label === "LangChain 语义分析")
              ? "未通过 · "
              : ""}
            语义判断 ·{" "}
            {
              {
                affirmed: "明确回应",
                uncertain: "尚未明确",
                irrelevant: "与事项无关",
                denied: "否定",
              }[result.verdict]
            }
          </b>
          <p>{result.reason}</p>
          {result.excerpt && reply.quote.includes(result.excerpt) && (
            <p>引用原话　“{result.excerpt}”</p>
          )}
        </div>
      )}
      {check.proposal && (
        <>
          <b>引用的历史方案</b>
          <Evidence items={[check.proposal]} />
        </>
      )}
      {failed
        .filter(
          (x) =>
            x.label !== "LangChain 语义分析" ||
            !result ||
            x.reason !== result.reason,
        )
        .map((x) => (
          <div className="pp-miss" key={x.label}>
            <b>未通过 · {x.label}</b>
            <p>{x.reason}</p>
          </div>
        ))}
      {!!passed.length && (
        <details open={!failed.length}>
          <summary>已通过 {passed.length} 项</summary>
          {passed.map((x) => (
            <p key={x.label}>
              <b>✓ {x.label}</b>　{x.reason}
            </p>
          ))}
        </details>
      )}
    </section>
  );
}

function Action({ run, send, busy, state, model }) {
  const p = run.pending,
    t = p.task || p.plan,
    code = t.dimension;
  const [semantic, setSemantic] = useState(
    Boolean(model && (state.semantic_review ?? run.case.external)),
  );
  const [comment, C] = useState(""),
    [author, A] = useState(run.case.decision_maker),
    [quote, Q] = useState(""),
    [primary, G] = useState(code);
  function submit(action, extra = {}) {
    send({ checkpoint: run.checkpoint, action, ...extra });
  }
  return (
    <div className="pp-act">
      <h3>{p.question}</h3>
      <b>
        {code} · {fields[code]}　/　{t.owner}　/　V{t.version}
      </b>
      <p>
        差距　{t.reason}　{t.refs.join(" · ")}
      </p>
      <p>行动　{t.action}</p>
      <p>
        <b>验收条件　</b>
        {t.criteria}
      </p>
      {p.node === "approve" ? (
        <>
          <button
            disabled={busy}
            className="pp-go"
            onClick={() => submit("approve")}
          >
            确认并下发本地任务
          </button>
          <details>
            <summary>更换主 GAP 或修订计划</summary>
            <select value={primary} onChange={(e) => G(e.target.value)}>
              {p.gaps.map((k) => (
                <option key={k} value={k}>
                  {k} {fields[k]}
                </option>
              ))}
            </select>
            <textarea
              placeholder="填写修订后的行动内容"
              value={comment}
              onChange={(e) => C(e.target.value)}
            />
            <button
              disabled={busy || !comment.trim()}
              onClick={() => submit("revise", { comment, primary })}
            >
              生成新版本
            </button>
          </details>
          <button disabled={busy} onClick={() => submit("stop")}>
            停止本轮，不下发
          </button>
        </>
      ) : p.node === "collect" ? (
        <>
          {p.feedback &&
            ((!state.check?.checks && !run.review_preview) ||
              state.acceptance?.action === "reject") && (
              <div className="pp-warn">
                {state.acceptance?.action === "reject" ? "人工退回 · " : ""}
                {p.feedback}
              </div>
            )}
          {run.review_preview && <p>以下为旧记录按当前离线规则补算的提示。</p>}
          <ReviewReport
            check={run.review_preview || state.check}
            reply={state.reply}
          />
          <label>
            本次复检方式
            <select
              value={semantic ? "model" : "local"}
              onChange={(e) => setSemantic(e.target.value === "model")}
            >
              <option value="local">离线规则 + 人工验收</option>
              <option value="model" disabled={!model}>
                {model
                  ? "LangChain + 规则 + 人工验收 · " + model
                  : "LangChain 未启用"}
              </option>
            </select>
          </label>
          <p>
            {semantic
              ? "将本单原话、任务及新答复发送到模型，可能产生费用。"
              : "本次不调用模型。" +
                (!model ? "启用 API 和 Worker 的模型配置后可选语义分析。" : "")}
          </p>
          <label>
            答复人
            <input value={author} onChange={(e) => A(e.target.value)} />
          </label>
          <label>
            新收到的原话
            <textarea
              rows={3}
              value={quote}
              onChange={(e) => Q(e.target.value)}
              placeholder="按提交时间记录，仅用于本地模拟"
            />
          </label>
          <div className="pp-two"></div>
          <button
            className="pp-go"
            disabled={busy || !quote.trim() || !author.trim()}
            onClick={() =>
              submit("submit", {
                semantic,
                reply: {
                  key: "R" + (run.history.length + 1),
                  project: run.case.project,
                  at: new Date().toISOString(),
                  author,
                  quote,
                },
              })
            }
          >
            提交证据并复检
          </button>
        </>
      ) : (
        <>
          {state.check?.checks ? (
            <ReviewReport check={state.check} reply={p.reply} />
          ) : (
            <Evidence items={[p.reply]} />
          )}
          <p>请核对决策人身份、原文及指标。系统只做初检。</p>
          <button
            className="pp-go"
            disabled={busy}
            onClick={() => submit("accept", { comment })}
          >
            验收并关闭 {code}
          </button>
          <textarea
            placeholder="验收备注或退回原因"
            value={comment}
            onChange={(e) => C(e.target.value)}
          />
          <button
            disabled={busy || !comment.trim()}
            onClick={() => submit("reject", { comment })}
          >
            退回补证
          </button>
        </>
      )}
    </div>
  );
}

function Inspector({
  run,
  steps,
  meta,
  selected,
  tab,
  setTab,
  send,
  busy,
  live,
  goLive,
}) {
  const n = meta.nodes.find((x) => x.id === selected),
    last = steps.filter((x) => x.node === selected).at(-1);
  const state = Object.assign(
    { case: run.case },
    ...steps.map((s) => s.output),
  );
  const pending = live && run.status === "WAITING";
  const assessStep = steps.find((x) => x.node === "assess");
  return (
    <>
      <div className="pp-tabs">
        {["业务进展", "输入输出", "状态", "Prompt", "源码"].map((t, i) => (
          <button
            key={t}
            className={tab === i ? "on" : ""}
            onClick={() => setTab(i)}
          >
            {t}
          </button>
        ))}
      </div>
      <div className="pp-body" key={tab + selected + run.checkpoint}>
        {!live && (
          <button className="pp-warn" onClick={goLive}>
            历史回放中 · 返回最新进度
          </button>
        )}
        {tab === 0 ? (
          <>
            {live && run.error && <div className="pp-warn">{run.error}</div>}
            {live && running(run) && (
              <p>
                {run.status === "QUEUED"
                  ? "等待后台领取，请确保 Worker 已启动。"
                  : "正在执行，请稍候…"}
              </p>
            )}
            {pending && (
              <Action
                run={run}
                send={send}
                busy={busy}
                state={state}
                model={meta.model}
              />
            )}
            {state.result && (
              <div className="pp-result">
                <h3>{state.result.outcome}</h3>后续待跟进　
                {state.result.remaining.join(" · ") || "无"}
                {state.closed && <Evidence items={[state.closed.evidence]} />}
              </div>
            )}
            {state.dimensions && (
              <>
                <h3>六维评分 · 分析时</h3>
                {Object.entries(fields).map(([k, v]) => {
                  const d = state.dimensions[k];
                  return (
                    <details className="pp-dim" key={k}>
                      <summary>
                        {k} {v}　
                        <b>{d.score == null ? "缺证" : d.score + " / 5"}</b>
                        <small>
                          {d.refs.join(" · ")}{" "}
                          {state.closed?.dimension === k
                            ? "已验收"
                            : k === state.primary
                              ? "主 GAP"
                              : ""}
                        </small>
                      </summary>
                      {d.draft_score != null && d.draft_score !== d.score && (
                        <p>
                          原始评分 {d.draft_score} / 5，证据校验后 {d.score} / 5
                        </p>
                      )}
                      {d.review_reason && (
                        <p className="pp-warn">{d.review_reason}</p>
                      )}
                      <p>{d.reason}</p>
                    </details>
                  );
                })}
              </>
            )}
            <h3>{run.title}</h3>
            <Evidence items={run.case.evidence} />
            {state.task && (
              <>
                <h3>本地任务</h3>
                <pre>{pretty(state.task)}</pre>
              </>
            )}
          </>
        ) : tab === 1 ? (
          <>
            <h3>{n.title}</h3>
            {n.id === "verify" && (
              <ReviewReport
                check={last?.output.check}
                reply={last?.params.reply}
              />
            )}
            <code>{n.id}</code>
            <p>{n.description}</p>
            <h4>输入 · {n.inputs.join(" / ")}</h4>
            <pre>
              {pretty(
                last?.params ||
                  Object.fromEntries(
                    n.inputs
                      .filter((k) => k in state)
                      .map((k) => [k, state[k]]),
                  ),
              )}
            </pre>
            <h4>输出 · 状态增量</h4>
            <pre>
              {last
                ? pretty(last.output)
                : pending && run.pending.node === n.id
                  ? pretty(run.pending)
                  : "尚未执行"}
            </pre>
            {last?.error && <div className="pp-warn">{last.error}</div>}
          </>
        ) : tab === 2 ? (
          <>
            <h3>State · 第 {steps.length} 步</h3>
            <p>
              按执行事件合并状态增量。下方列出本轮暂停和完成时保存的检查点。
            </p>
            <pre>{pretty(state)}</pre>
            <h4>Thread ID</h4>
            <code>{run.id}</code>
            <h4>最近保存的 Checkpoint</h4>
            <code>{run.checkpoint || "尚无"}</code>
            <pre>{pretty(run.history)}</pre>
          </>
        ) : tab === 3 ? (
          <>
            {steps
              .filter((x) => x.node === "verify")
              .slice()
              .reverse()
              .map((x) => {
                const check = x.output?.check,
                  m = check?.semantic;
                return (
                  <details key={x.params.reply.key} open={x === last}>
                    <summary>
                      证据复检 · {x.params.reply.key} ·{" "}
                      {m?.analysis
                        ? "LangChain"
                        : m
                          ? "语义分析不可用"
                          : "离线规则"}
                    </summary>
                    {m?.request && (
                      <>
                        <h4>System</h4>
                        <pre>{x.exchange?.system ?? m.system}</pre>
                        <h4>User</h4>
                        <pre>{x.exchange?.user ?? m.request}</pre>
                        <h4>模型返回原文</h4>
                        <pre>{x.exchange?.response ?? "此记录未保存原文"}</pre>
                        <h4>结构化判断</h4>
                      </>
                    )}
                    {m && <pre>{pretty(m.analysis || m.error)}</pre>}
                  </details>
                );
              })}
            <h3>六维分析 · assess</h3>
            <p>
              {run.case.external
                ? assessStep
                  ? "LangChain · " + (state.usage?.mode || meta.model)
                  : "当前进度尚未记录模型响应"
                : "离线演示，以下上下文未发送至模型。"}
            </p>
            <h4>System</h4>
            <pre>{assessStep?.exchange?.system ?? state.prompt?.system}</pre>
            <h4>User</h4>
            <pre>
              {assessStep?.exchange?.user ||
                assessStep?.params.request ||
                state.prompt?.user}
            </pre>
            <h4>模型调用记录 · {live ? "全程" : "回放至当前步骤"}</h4>
            <pre>
              {pretty(
                live
                  ? run.calls
                  : run.calls.slice(0, steps.filter((x) => x.exchange).length),
              )}
            </pre>
            {run.case.external && assessStep && (
              <>
                <h4>模型返回原文</h4>
                <pre>{assessStep.exchange?.response ?? "此记录未保存原文"}</pre>
              </>
            )}
            <h4>结构化草稿</h4>
            <pre>{pretty(state.draft)}</pre>
          </>
        ) : (
          <>
            <h3>{n.title}</h3>
            <p>agents/ppvvcc_v1/graph.py · 第 {n.line} 行</p>
            <pre>{n.source}</pre>
            <details>
              <summary>查看 StateGraph 构建及条件路由</summary>
              <pre>{meta.graph_source}</pre>
            </details>
          </>
        )}
      </div>
    </>
  );
}
export default function PPDebug({ api, fail, back }) {
  const [external, mode] = useState(false),
    [draftId, resetDraft] = useState(0),
    [meta, M] = useState(),
    [list, L] = useState([]),
    [run, R] = useState(),
    [selected, S] = useState("context"),
    [tab, T] = useState(0),
    [frame, F] = useState(null),
    [play, B] = useState(false),
    [busy, U] = useState(false),
    [loading, H] = useState(true);
  const generation = useRef(0),
    key = useRef(null);
  const steps = run?.trace || [],
    live = frame === null,
    shown = live ? steps : steps.slice(0, frame);
  const waiting = live && run?.status === "WAITING" ? run.pending.node : null;
  function focus(r) {
    B(false);
    F(null);
    T(0);
    S(r?.pending?.node || r?.trace.at(-1)?.node || "context");
  }
  async function open(id) {
    let token = ++generation.current;
    U(true);
    try {
      const [r, rows] = await Promise.all([
        api(apiRoot + "/" + id),
        api(apiRoot),
      ]);
      if (token !== generation.current) return;
      R(r);
      L(rows);
      focus(r);
    } catch (e) {
      fail(e);
    } finally {
      if (token === generation.current) U(false);
    }
  }
  useEffect(() => {
    let ok = true;
    Promise.all([api("ppvvcc"), api(apiRoot)])
      .then(([m, rows]) => {
        if (!ok) return;
        M(m);
        mode(Boolean(m.model));
        L(rows);
        if (rows.length) open(rows[0].id);
      })
      .catch(() => fail(Error("无法加载 PPVVCC，请重启新版 API 和 Worker。")))
      .finally(() => ok && H(false));
    return () => {
      ok = false;
      ++generation.current;
    };
  }, []);
  useEffect(() => {
    if (!running(run)) return;
    const token = generation.current;
    const timer = setTimeout(async () => {
      try {
        const r = await api(apiRoot + "/" + run.id);
        if (token !== generation.current) return;
        R(r);
        if (!running(r)) {
          focus(r);
          L(await api(apiRoot));
        }
      } catch (e) {
        fail(e);
      }
    }, 800);
    return () => clearTimeout(timer);
  }, [run, busy]);
  useEffect(() => {
    if (!play) return;
    if (frame >= steps.length) {
      B(false);
      return;
    }
    const timer = setTimeout(() => jump(frame + 1), 1250);
    return () => clearTimeout(timer);
  }, [frame, play]);
  async function post(path, body) {
    if (busy) return;
    U(true);
    try {
      const { id } = await api(path, body);
      await open(id);
    } catch (e) {
      fail(e);
      U(false);
    }
  }
  function jump(index) {
    F(index);
    S(steps[index - 1]?.node || "context");
    T(1);
  }
  function choose(id) {
    B(false);
    S(id);
    if (run) T(id === waiting ? 0 : 1);
  }
  if (!meta)
    return (
      <div className="empty">
        {loading ? "加载业务图…" : "请检查服务版本后刷新页面"}
      </div>
    );
  const current = meta.nodes.find((x) => x.id === selected);
  return (
    <div className="pp">
      <div className="pp-toolbar">
        {back}
        <div>
          <h2>
            旧版 PPVVCC 记录 <span>V1</span>
          </h2>
          <p>商机攻坚　/　六维分析 → 主 GAP → 行动计划 → 证据复检</p>
        </div>
        <div className="pp-controls">
          <select
            aria-label="调试历史"
            disabled={busy}
            value={run?.id || ""}
            onChange={(e) => open(e.target.value)}
          >
            <option value="" disabled>
              历史记录
            </option>
            {list.map((r) => (
              <option value={r.id} key={r.id}>
                {names[r.status]} · {r.title} · {clock(r.created)}
              </option>
            ))}
          </select>
          <button
            disabled={busy}
            onClick={() =>
              run ? open(run.id) : api(apiRoot).then(L).catch(fail)
            }
            title="刷新"
          >
            <RefreshCw />
          </button>
        </div>
      </div>
      <div className="pp-layout">
        <div className="pp-left">
          <div className="pp-head">
            <strong>
              <Activity />
              执行图
            </strong>
            <span>{run ? names[run.status] : "准备运行"}</span>
            <small>只读 · 点击节点查看数据</small>
          </div>
          <ReactFlowProvider>
            <Diagram
              meta={meta}
              steps={shown}
              selected={selected}
              choose={choose}
              waiting={waiting}
              external={run?.case.external ?? external}
            />
          </ReactFlowProvider>
          <div className="pp-line">
            <span>● 已执行</span>
            <span>● 等待操作</span>
            <span>┄ 条件分支</span>
            <small>
              {live
                ? run?.calls.length || 0
                : shown.filter((x) => x.exchange).length}{" "}
              次模型调用
            </small>
          </div>
          {run ? (
            <div className="pp-player">
              <button
                title="上一步"
                disabled={!shown.length}
                onClick={() => {
                  B(false);
                  jump(shown.length - 1);
                }}
              >
                <ChevronLeft />
              </button>
              <button
                disabled={!steps.length || running(run)}
                onClick={() => {
                  if (live || frame === steps.length) jump(0);
                  B(!play);
                }}
              >
                {play ? <Pause /> : <Play />}回放
              </button>
              <button
                title="下一步"
                disabled={shown.length === steps.length}
                onClick={() => {
                  B(false);
                  jump(shown.length + 1);
                }}
              >
                <ChevronRight />
              </button>
              <input
                aria-label="步骤"
                type="range"
                min={0}
                max={steps.length}
                value={shown.length}
                onChange={(e) => {
                  B(false);
                  jump(Number(e.target.value));
                }}
              />
              <span>
                {shown.length} / {steps.length}
              </span>
              <button onClick={() => focus(run)}>最新进度</button>
            </div>
          ) : (
            <div className="pp-hint">
              <b>{current.title}</b>　{current.description}
              <br />
              <code>
                agents/ppvvcc_v1/graph.py · {current.id}()　输入 {current.inputs.join(" / ")}
              </code>
            </div>
          )}
        </div>
        <div className="pp-right">
          {run ? (
            <Inspector
              {...{
                run,
                steps: shown,
                meta,
                selected,
                tab,
                setTab: T,
                busy,
                live,
              }}
              goLive={() => focus(run)}
              send={(body) => post(apiRoot + "/" + run.id + "/resume", body)}
            />
          ) : (
            <div className="pp-body">
              请从上方选择旧版记录。新分析请返回调试列表。
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
