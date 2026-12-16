import React, { useEffect, useState } from "react";
import {
  Target,
  ScanSearch,
  ArrowRight,
  ArrowLeft,
  Search,
  RefreshCw,
  Play,
  Workflow,
  History,
} from "lucide-react";
import { ReactFlowProvider } from "@xyflow/react";
import Canvas, { metadata } from "./Canvas";
import Inspector from "./Inspector";
import "./debugDirectory.css";

export function BackToAgents({ onBack }) {
  return (
    <button type="button" className="outline debug-back" onClick={onBack}>
      <ArrowLeft />
      调试列表
    </button>
  );
}

export function DebugDirectory({ api, choose }) {
  const [rows, setRows] = useState([]),
    [query, search] = useState(""),
    [loading, setLoading] = useState(true),
    [error, setError] = useState("");
  async function refresh() {
    setLoading(true);
    setError("");
    try {
      const agents = await api("debug-agents");
      setRows(agents);
    } catch {
      setError("无法读取调试列表，请检查 FastAPI 是否已更新并重启。");
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    refresh();
  }, []);
  const filtered = rows.filter(
    (a) =>
      a.page !== "pp" &&
      [a.title, a.code, a.category]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  return (
    <main className="debug-index">
      <div className="debug-tools">
        <div>
          <h2>Agent 调试列表</h2>
          <p>选择要调试的 Agent，查看执行图、节点数据和调试记录。</p>
        </div>
        {rows.some((a) => a.page === "pp") && (
          <button
            className="outline"
            onClick={() => choose(rows.find((a) => a.page === "pp"))}
          >
            旧版 PPVVCC 记录
          </button>
        )}
        <div className="debug-search">
          <Search />
          <input
            aria-label="搜索 Agent"
            placeholder="搜索名称或编码"
            value={query}
            onChange={(e) => search(e.target.value)}
          />
          <button disabled={loading} onClick={refresh} title="刷新调试列表">
            <RefreshCw />
            刷新
          </button>
        </div>
      </div>
      {error ? (
        <p role="alert">{error}</p>
      ) : loading ? (
        <p>正在读取可调试的 Agent…</p>
      ) : filtered.length === 0 ? (
        <p>没有符合条件的 Agent。</p>
      ) : (
        <div className="debug-grid">
          {filtered.map((a) => {
            const { page, category, description, input } = a;
            const Icon =
              page === "pp"
                ? Target
                : page === "leadDebug"
                  ? ScanSearch
                  : Workflow;
            return (
              <button
                key={a.code}
                className={"debug-agent debug-" + page}
                onClick={() => choose(a)}
              >
                <span className="debug-name">
                  <i>
                    <Icon />
                  </i>
                  <span>
                    <strong>{a.title}</strong>
                    <code>{a.code}</code>
                  </span>
                  <small>{category}</small>
                </span>
                <span className="debug-desc">{description}</span>
                <span className="debug-input">调试输入　{input}</span>
                <span className="debug-numbers">
                  <Workflow />V{a.version} · {a.nodes} 个节点 <History />
                  {a.total} 次调试
                </span>
                <span className="debug-enter">
                  <small>
                    {a.latest
                      ? "最近调试　" +
                        new Date(a.latest).toLocaleString("zh-CN", {
                          hour12: false,
                        })
                      : "暂无调试记录"}
                  </small>
                  进入调试 <ArrowRight />
                </span>
              </button>
            );
          })}
        </div>
      )}
    </main>
  );
}

export function LeadDebug({ graph, book, launch, onBack, history, open }) {
  const [id, choose] = useState("validate_input");
  const latest = book.history[0],
    nodes = metadata(graph, book, latest.flow);
  const rows = history.filter(
    (r) => r.execution_mode === "debug" && r.agent_code === book.code,
  );
  return (
    <>
      <div className="title debug-lead-title">
        <div className="heading">
          <BackToAgents onBack={onBack} />
          <h2>{book.title}</h2>
          <span className="tag">已发布 V{latest.version}</span>
        </div>
        <div className="buttons">
          <select
            aria-label="线索调试记录"
            value=""
            disabled={!rows.length}
            onChange={(e) => open(e.target.value)}
          >
            <option value="">调试记录 · {rows.length} 次</option>
            {rows.map((r) => (
              <option key={r.task_id} value={r.task_id}>
                {new Date(r.created_at).toLocaleString("zh-CN")} ·{" "}
                {r.profile.industry?.join("、")} · {r.task_id.slice(0, 8)}
              </option>
            ))}
          </select>
          <button className="primary" onClick={launch}>
            <Play />
            新建调试
          </button>
        </div>
      </div>
      <main className="workspace lead-preview">
        <div className="canvas">
          <div className="stats">
            <div>
              <Workflow />
              已发布执行图 · {nodes.length} 个节点
            </div>
          </div>
          <ReactFlowProvider>
            <Canvas
              flow={latest.flow}
              nodes={nodes}
              selected={id}
              choose={choose}
            />
          </ReactFlowProvider>
          <footer>
            点击节点查看处理逻辑与源码。新建调试使用样本企业和模拟 CRM。
          </footer>
        </div>
        <Inspector
          key={id}
          graph={{ ...graph, nodes }}
          id={id}
          events={[]}
          locked
        />
      </main>
    </>
  );
}
