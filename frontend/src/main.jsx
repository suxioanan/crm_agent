import Resources from "./Resources";
import React, { useState, useEffect, useRef } from "react";
import {
  Layers3,
  Workflow,
  History,
  Plus,
  ChevronRight,
  X,
  Play,
  RotateCcw,
  Clock3,
  ArrowRight,
  Pause,
  Terminal,
  Building2,
  Activity,
} from "lucide-react";
import { createRoot } from "react-dom/client";
import { ReactFlowProvider } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import "./style.css";
import { fmt } from "./nodes";
import Canvas, { metadata } from "./Canvas";
import { Designer, Agents } from "./Designer";
import "./designer.css";
import { Boxes, Settings2, Radio } from "lucide-react";
import Inspector from "./Inspector";
import Launch from "./Launch";
import PPDebug from "./PPDebug";
import { DebugDirectory, BackToAgents, LeadDebug } from "./DebugDirectory";

const AgentDebug = React.lazy(() => import("./AgentDebug"));
const FlowStudio = React.lazy(() => import("./FlowStudio"));
const statuses = {
  WAITING_REVIEW: "待审核",
  COMPLETED: "已完成",
  FAILED: "失败",
  QUEUED: "排队中",
  RUNNING: "执行中",
  PARTIAL_COMPLETED: "部分完成",
  CANCELLED: "已取消",
};
const time = (x) =>
  new Date(x.includes("T") ? x : x.replace(" ", "T") + "Z").toLocaleString(
    "zh-CN",
    { hour12: false },
  );
const busy = (s) => ["RUNNING", "QUEUED"].includes(s);
const label = (p) =>
  (p?.industry || []).join("、") +
  " · " +
  ((p?.regions || []).join("、") || "所有地区");
async function api(path, body) {
  const r = await fetch(
    "/api/" + path,
    body
      ? {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Workbench": "local",
          },
          body: JSON.stringify(body),
        }
      : {},
  );
  if (path === "workflow" && r.status === 404)
    throw Error(
      "当前 API 还没有流程编排接口，请重启 FastAPI 和 Worker 后刷新。",
    );
  const result = await r.json();
  if (!r.ok)
    throw Error(
      typeof result.detail === "string"
        ? result.detail
        : "请检查输入或刷新页面后再试",
    );
  return result;
}
function Tag({ status }) {
  return <span className={"tag " + status}>{statuses[status] || status}</span>;
}
function App() {
  const unsaved = useRef(false);
  const [book, setBook] = useState(),
    [flow, setFlow] = useState(),
    [dirty, dirtyFlag] = useState(false);
  function update(book) {
    setBook(book);
    setFlow((book.draft || book.history[0]).flow);
    dirtyFlag(false);
  }
  function change(f) {
    setFlow(f);
    dirtyFlag(true);
    Err("");
  }
  function launch(flow, version) {
    M({ flow, version, request_id: crypto.randomUUID() });
  }
  function latest() {
    const v = book.history[0];
    launch(v.flow, v.version);
  }
  useEffect(() => {
    if (!dirty) return;
    const guard = (e) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirty]);

  const [graph, G] = useState(),
    [run, D] = useState(),
    [history, H] = useState([]),
    [page, P] = useState("debug"),
    [agentCode, setAgentCode] = useState(null),
    [selected, S] = useState("human_review"),
    [modal, M] = useState(false),
    [error, Err] = useState(""),
    [locked, L] = useState(false);
  const [query, Q] = useState(""),
    [mode, Mode] = useState("all");
  const [frame, F] = useState(null),
    [playing, B] = useState(false),
    [connected, C] = useState(true);
  const filtered = history.filter(
    (r) =>
      (mode === "all" || r.execution_mode === mode) &&
      [r.task_id, r.trace_id, label(r.profile)]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const stream = useRef(),
    current = useRef();
  const task = run?.task,
    id = task?.task_id,
    all = run?.events || [];
  const replay = frame !== null;
  const snapshots = all.filter((e) =>
    ["finish", "pause", "error"].includes(e.kind),
  );
  const events = replay ? all.slice(0, all.indexOf(snapshots[frame]) + 1) : all;
  const steps = Object.fromEntries(
    events.filter((e) => e.node).map((e) => [e.node, e]),
  );
  function stop() {
    B(false);
    F(null);
  }
  function fail(e) {
    Err(e.message || String(e));
    L(false);
  }
  async function list() {
    const rows = await api("runs");
    H(rows);
    return rows;
  }
  const debugPage = ["debug", "generic", "pp", "leadDebug", "leadRun"].includes(
    page,
  );
  function backToAgents() {
    stop();
    Err("");
    P("debug");
  }
  function enterDebug(agent) {
    const view = agent.page;
    setAgentCode(agent.code);
    Err("");
    stop();
    P(view);
    if (view === "leadDebug") list().catch(fail);
  }
  async function load(key, destination = "flow") {
    stop();
    stream.current?.close();
    current.current = key;
    const data = await api("runs/" + key);
    if (current.current !== key) return;
    D(data);
    P(destination);
    S(data.events.findLast((e) => e.node)?.node || "validate_input");
    if (busy(data.task.status) || data.task.status === "CANCEL_REQUESTED")
      subscribe(key, data.events.at(-1)?.id || 0);
  }
  // 每次运行独立订阅。历史回放只读取事件数组，不重跑模型及 CRM。
  function subscribe(key, after = 0) {
    stream.current?.close();
    const es = (stream.current = new EventSource(
      "/api/runs/" + key + "/events?after=" + after,
    ));
    es.onopen = () => C(true);
    es.onerror = () => C(false);
    es.onmessage = async (message) => {
      if (current.current !== key) return;
      const row = JSON.parse(message.data);
      if (row.kind === "status") {
        D((old) =>
          old ? { ...old, task: { ...old.task, status: row.status } } : old,
        );
        return;
      }
      if (row.kind === "idle") {
        es.close();
        try {
          const data = await api("runs/" + key);
          if (current.current === key) {
            D(data);
            S(data.events.findLast((e) => e.node)?.node || "validate_input");
          }
          await list();
        } catch (e) {
          fail(e);
        }
        return;
      }
      if (row.node) S(row.node);
      D((old) =>
        !old || old.events.some((x) => x.id === row.id)
          ? old
          : { ...old, events: [...old.events, row] },
      );
    };
  }
  useEffect(() => {
    Promise.all([api("graph"), api("workflow")])
      .then(([g, w]) => {
        G(g);
        update(w);
      })
      .catch(fail);
    const close = (e) => {
      if (e.key === "Escape") M(false);
    };
    document.addEventListener("keydown", close);
    return () => {
      stream.current?.close();
      document.removeEventListener("keydown", close);
    };
  }, []);
  useEffect(() => {
    if (!playing) return;
    if (frame >= snapshots.length - 1) {
      B(false);
      return;
    }
    const t = setTimeout(() => jump(frame + 1), 1150);
    return () => clearTimeout(t);
  }, [frame, playing]);
  // 审核与 CRM 回执由其他进程产生。等待期间获取新状态，历史页也定时发现来自业务 API 的任务。
  useEffect(() => {
    const timer = setInterval(async () => {
      if (
        document.hidden ||
        locked ||
        replay ||
        ["pp", "generic", "debug", "leadDebug"].includes(page)
      )
        return;
      try {
        if (page === "history" || !id) {
          await list();
          return;
        }
        if (task.status === "WAITING_REVIEW") {
          const fresh = await api("runs/" + id);
          if (current.current !== id) return;
          D(fresh);
          if (busy(fresh.task.status))
            subscribe(id, fresh.events.at(-1)?.id || 0);
        }
      } catch (e) {
        fail(e);
      }
    }, 2400);
    return () => clearInterval(timer);
  }, [page, id, task?.status, locked, replay]);
  function jump(i) {
    F(i);
    S(snapshots[i].node);
  }
  function play() {
    if (!replay || frame === snapshots.length - 1) jump(0);
    B(!playing);
  }
  async function start(body) {
    L(true);
    Err("");
    try {
      const { task_id: key } = await api("runs", {
        ...body,
        preview: modal.version === 0 ? modal.flow : undefined,
        expected_version: modal.version,
        request_id: modal.request_id,
      });
      stop();
      M(false);
      P(["leadDebug", "leadRun"].includes(page) ? "leadRun" : "flow");
      current.current = key;
      S("validate_input");
      D({
        task: {
          task_id: key,
          target_profile: body.profile,
          status: "QUEUED",
          execution_mode: "debug",
          workflow_version: modal.version,
        },
        workflow: modal.flow,
        events: [],
        items: [],
      });
      subscribe(key);
    } catch (e) {
      fail(e);
    } finally {
      L(false);
    }
  }
  async function decide(item, decision) {
    L(true);
    Err("");
    try {
      const data = await api("runs/" + id + "/review/" + item.item_id, {
        decision,
        version: item.version,
      });
      if (current.current === id) {
        D(data);
        if (busy(data.task.status)) subscribe(id, data.events.at(-1)?.id || 0);
      }
      await list();
    } catch (e) {
      fail(e);
      await load(id);
    } finally {
      L(false);
    }
  }
  const total = events.reduce((n, e) => n + (e.ms || 0), 0);
  const calls = events.flatMap((e) => e.calls || []).filter((x) => !x.preview);
  const tokens = calls.some(
    (x) => x.input_tokens == null || x.output_tokens == null,
  )
    ? "未知"
    : calls.reduce((n, c) => n + c.input_tokens + c.output_tokens, 0);
  const runtimeNodes =
    graph && book && run?.workflow ? metadata(graph, book, run.workflow) : [];
  const pending = task?.status === "WAITING_REVIEW";
  return (
    <>
      <header>
        <div className="brand">
          <Layers3 />
          CRM Agent
        </div>
        <nav>
          {[
            ["debug", "LangGraph 调试", Activity],
            ["agents", "线索 Agent", Boxes],

            ["design", "线索编排", Workflow],
            ["flow", "运行监控", Radio],
            ["history", "运行历史", History],
            ["settings", "资源与评测", Settings2],
            ["studio", "旧版工作流", Workflow],
          ].map(([key, name, Icon]) => (
            <button
              key={key}
              className={
                page === key || (key === "debug" && debugPage) ? "on" : ""
              }
              onClick={() => {
                if (
                  ["studio", "settings"].includes(page) &&
                  key !== page &&
                  unsaved.current &&
                  !confirm("有未保存的修改，确认离开？")
                )
                  return;
                stop();
                P(key);
                Err("");
                if (key === "history" || key === "agents" || key === "flow")
                  list()
                    .then((rows) => {
                      if (key === "flow" && !id && rows.length)
                        load(rows[0].task_id).catch(fail);
                    })
                    .catch(fail);
              }}
            >
              <Icon />
              {name}
            </button>
          ))}
        </nav>
        <div className="local">
          <i className={connected ? "" : "off"} />
          {connected ? "当前租户 · " + (graph?.tenant || "…") : "正在重连"}
        </div>
      </header>
      {error && (
        <div className="toast" role="alert">
          {error}
          <button onClick={() => Err("")}>
            <X />
          </button>
        </div>
      )}
      {graph && modal && (
        <Launch
          choice={modal}
          close={() => M(false)}
          graph={graph}
          start={start}
          locked={locked}
        />
      )}
      {page === "debug" ? (
        <DebugDirectory api={api} choose={enterDebug} />
      ) : page === "generic" ? (
        <React.Suspense fallback={<div className="empty">加载 Agent…</div>}>
          <AgentDebug
            key={agentCode}
            code={agentCode}
            api={api}
            back={<BackToAgents onBack={backToAgents} />}
          />
        </React.Suspense>
      ) : page === "pp" ? (
        <PPDebug
          api={api}
          fail={fail}
          back={<BackToAgents onBack={backToAgents} />}
        />
      ) : !book || !graph ? (
        <div className="empty">正在加载流程定义…</div>
      ) : page === "leadDebug" ? (
        <LeadDebug
          graph={graph}
          book={book}
          launch={latest}
          history={history}
          onBack={backToAgents}
          open={(key) => load(key, "leadRun").catch(fail)}
        />
      ) : page === "studio" ? (
        <React.Suspense fallback={<div className="empty">加载旧版工作流…</div>}>
          <FlowStudio api={api} fail={fail} unsaved={unsaved} />
        </React.Suspense>
      ) : page === "design" ? (
        <Designer
          {...{ graph, book, flow, change, dirty, api, update, launch, fail }}
        />
      ) : page === "agents" ? (
        <Agents
          {...{ graph, book, launch, history }}
          open={() => P("design")}
        />
      ) : page === "settings" ? (
        <Resources api={api} fail={fail} unsaved={unsaved} />
      ) : page === "history" ? (
        <main className="history">
          <div className="row">
            <h2>
              运行历史 <small>{history.length} 次运行</small>
            </h2>
            <button className="primary" onClick={latest}>
              <Plus />
              测试已发布版本
            </button>
          </div>
          <div className="filters">
            {["all", "production", "debug"].map((m) => (
              <button
                key={m}
                className={mode === m ? "chosen" : ""}
                onClick={() => Mode(m)}
              >
                {{ all: "全部", production: "业务任务", debug: "调试任务" }[m]}
              </button>
            ))}
            <input
              placeholder="搜索任务 ID、Trace ID 或行业"
              value={query}
              onChange={(e) => Q(e.target.value)}
            />
          </div>
          <div className="records">
            {!filtered.length && (
              <div className="empty">没有符合条件的运行记录</div>
            )}
            {filtered.map((r) => (
              <button
                key={r.task_id}
                onClick={() => load(r.task_id).catch(fail)}
              >
                <code title={r.task_id}>#{r.task_id.slice(0, 8)}</code>
                <span className={"tag " + r.execution_mode}>
                  {r.execution_mode === "debug" ? "调试" : "业务"}
                </span>
                <span>
                  {r.workflow_version ? "V" + r.workflow_version : "草稿"}
                </span>
                <b>{label(r.profile)}</b>
                <small>
                  {r.created_at ? time(r.created_at.trim()) : "时间未知"}
                </small>
                <Tag status={r.status} />
                <ChevronRight />
              </button>
            ))}
          </div>
        </main>
      ) : !task || !graph ? (
        <div className="empty welcome">
          {graph ? (
            <>
              <h2>企业线索发现</h2>
              <p>
                可从运行历史查看 API 提交的任务，或新建调试任务。请先启动
                Worker。
              </p>
              <button className="primary" onClick={latest}>
                测试已发布版本
              </button>
            </>
          ) : (
            "正在连接统一服务…"
          )}
        </div>
      ) : (
        <>
          <div className="title">
            <div>
              <div className="heading">
                {page === "leadRun" && <BackToAgents onBack={backToAgents} />}
                <h2>企业线索发现</h2>
                <span className={"tag " + task.execution_mode}>
                  {task.execution_mode === "debug" ? "调试" : "业务 · 只读"}
                </span>
                {replay ? (
                  <span className="tag">历史回放</span>
                ) : (
                  <Tag status={task.status} />
                )}
              </div>
              <div className="sub">
                <code title={id}>#{id.slice(0, 8)}</code>
                <span>
                  {task.workflow_version
                    ? "V" + task.workflow_version
                    : "草稿快照"}
                </span>
                <span>{label(task.target_profile)}</span>
                <span title={task.trace_id}>
                  {{
                    api: "业务 API",
                    workbench: "工作台",
                    cli: "命令行",
                    legacy: "历史任务",
                    followup: "补查",
                    direct: "本地调用",
                  }[task.trigger_source] || "工作台"}{" "}
                  · {task.operator_id || "local"}
                </span>
                {task.trigger_source === "legacy" && !all.length && (
                  <span>升级前未采集节点快照</span>
                )}
              </div>
            </div>
            <div className="buttons">
              <button
                className="outline"
                disabled={locked || busy(task.status) || !snapshots.length}
                onClick={play}
              >
                {playing ? <Pause /> : <RotateCcw />}
                {playing ? "暂停回放" : replay ? "继续回放" : "回放"}
              </button>
              <button
                className="primary"
                onClick={latest}
                disabled={locked || busy(task.status)}
              >
                <Plus />
                测试已发布版本
              </button>
            </div>
          </div>
          <main className="workspace">
            <div className="canvas">
              <div className="stats">
                <div>
                  <Workflow />
                  业务节点 <b>{runtimeNodes.length}</b>
                </div>
                <div>
                  <Clock3 />
                  耗时 <b>{fmt(total)}</b>
                </div>
                <div>
                  <Activity />
                  Token <b>{tokens}</b>
                </div>
                <div>
                  <Building2 />
                  匹配 / 送审{" "}
                  <b>
                    {steps.match_profile?.output?.matched_candidates?.length ??
                      "—"}{" "}
                    /{" "}
                    {steps.persist_review_items?.output?.review_item_ids
                      ?.length ?? "—"}
                  </b>
                </div>
              </div>
              <ReactFlowProvider>
                <Canvas
                  flow={run.workflow}
                  nodes={runtimeNodes}
                  completed={!busy(task.status)}
                  fitKey={id}
                  steps={steps}
                  selected={selected}
                  choose={(n) => {
                    S(n);
                    B(false);
                  }}
                />
              </ReactFlowProvider>
              <footer>
                {replay ? (
                  <>
                    <button onClick={play}>
                      {playing ? <Pause /> : <Play />}
                    </button>
                    <input
                      aria-label="回放进度"
                      type="range"
                      min="0"
                      max={snapshots.length - 1}
                      value={frame}
                      onChange={(e) => {
                        B(false);
                        jump(+e.target.value);
                      }}
                    />
                    {frame + 1} / {snapshots.length}
                    <button
                      onClick={() => {
                        stop();
                        S(
                          all.findLast((e) => e.node)?.node || "validate_input",
                        );
                      }}
                    >
                      退出回放
                    </button>
                  </>
                ) : (
                  <>
                    <Terminal />{" "}
                    {task.error
                      ? "运行失败 · " + task.error
                      : pending
                        ? run.items.some((i) => i.review_status === "PENDING")
                          ? "等待人工审核"
                          : "等待后续处理或 CRM 回执"
                        : busy(task.status)
                          ? task.status === "QUEUED"
                            ? "已入队，等待 Worker 领取"
                            : "正在执行工作流…"
                          : "本次运行已结束"}
                    {pending && (
                      <button onClick={() => S("human_review")}>
                        {task.execution_mode === "debug"
                          ? "审核候选"
                          : "查看候选"}{" "}
                        <ArrowRight />
                      </button>
                    )}
                  </>
                )}
              </footer>
            </div>
            <Inspector
              key={id + selected + replay}
              graph={{ ...graph, nodes: runtimeNodes }}
              id={selected}
              events={events}
              run={run}
              replay={replay}
              decide={decide}
              locked={locked || busy(task.status)}
            />
          </main>
        </>
      )}
    </>
  );
}
createRoot(document.getElementById("root")).render(<App />);
