import React, { useEffect, useState, useRef } from "react";
import { ReactFlowProvider } from "@xyflow/react";
import {
  Plus,
  X,
  Workflow,
  Save,
  Play,
  UploadCloud,
  LayoutGrid,
  RotateCcw,
  Trash2,
  SquareCode,
  GitBranch,
  Settings2,
  Info,
  Check,
  ChevronRight,
  ScanSearch,
  Boxes,
  History,
} from "lucide-react";
import Canvas, { metadata, arrange, customIcons } from "./Canvas";
import { Json } from "./Inspector";

const versionLabel = (v) => (v ? "V" + v : "草稿");
export function Agents({ graph, book, open, launch, history }) {
  const latest = book.history[0];
  return (
    <main className="agents">
      <div className="row">
        <div>
          <h2>线索 Agent</h2>
          <p>当前租户 · {graph.tenant}</p>
        </div>
        <span className="tag">企业线索发现</span>
      </div>
      <section className="agentCard">
        <div className="row">
          <i className="icon">
            <ScanSearch />
          </i>
          <span className="tag COMPLETED">已发布 · V{latest.version}</span>
        </div>
        <h2>{book.title}</h2>
        <code>{book.code}</code>
        <p>
          按行业和地区搜索企业，依据来源证据提取业务信号，匹配画像并评分，生成待审核线索。
        </p>
        <div className="agentFacts">
          <span>{latest.flow.nodes.length} 个业务节点</span>
          <span>{history.length} 次运行</span>
          <span>{book.draft ? "有未发布草稿" : "无草稿"}</span>
        </div>
        <div className="actions">
          <button onClick={() => launch(latest.flow, latest.version)}>
            <Play />
            测试已发布版本
          </button>
          <button className="primary" onClick={open}>
            流程编排
            <ChevronRight />
          </button>
        </div>
      </section>
    </main>
  );
}

export function Settings({ graph }) {
  return (
    <main className="agents">
      <h2>模型配置</h2>
      <section className="agentCard">
        <i className="icon">
          <Boxes />
        </i>
        <h2>{graph.model || "离线模式"}</h2>
        <p>
          仅“提取企业事实”节点可调用模型。工作台测试需要主动勾选模型调用。历史调用的提示词、结构化响应、耗时及
          Token 在该节点的 Prompt 页签查看。
        </p>
        <h4>服务端配置 · .env.local</h4>
        <p>
          通过 LEAD_AGENT_MODEL_PROVIDER 选择供应商，LEAD_AGENT_MODEL
          指定模型。配置对应的 API 密钥和 LEAD_AGENT_LLM_EXTRACTION_ENABLED
          后，重启 FastAPI 与 Worker。
        </p>
        <p>工作台不展示密钥。流程中可选择始终离线，覆盖服务端模型开关。</p>
      </section>
    </main>
  );
}

function Configure({ node: n, flow, change, remove, graph, nodes, connect }) {
  const [tab, T] = useState("配置");
  const Icon = n.Icon;
  const is = (id) => n.kind === id;
  function patch(values) {
    change({
      ...flow,
      nodes: flow.nodes.map((x) => (x.id === n.id ? { ...x, ...values } : x)),
    });
  }
  function settings(values) {
    change({ ...flow, ...values });
  }
  return (
    <aside className="config">
      <div className="inspectHead">
        <i className={"icon c" + (n.index + 1)}>
          <Icon />
        </i>
        <div>
          <h3>{n.title}</h3>
          <code>{n.id}</code>
        </div>
        {n.index < 0 && (
          <button title="删除节点" className="red" onClick={() => remove(n)}>
            <Trash2 />
          </button>
        )}
      </div>
      <div className="tabs">
        {["配置", "输入输出", "源码"].map((t) => (
          <button
            className={tab === t ? "on" : ""}
            onClick={() => T(t)}
            key={t}
          >
            {t}
          </button>
        ))}
      </div>
      <div className="scroll">
        {tab === "配置" && (
          <>
            <h4>处理逻辑</h4>
            <p>{n.logic}</p>
            {is("search") && (
              <label>
                搜索数量上限（1–50）
                <input
                  type="number"
                  min="1"
                  max="50"
                  value={flow.max_results}
                  onChange={(e) =>
                    settings({ max_results: Number(e.target.value) })
                  }
                />
              </label>
            )}
            {is("extract") && (
              <>
                <label>
                  推理方式
                  <select
                    value={flow.model_policy}
                    onChange={(e) => settings({ model_policy: e.target.value })}
                  >
                    <option value="configured">
                      跟随服务端 · {graph.model || "当前离线"}
                    </option>
                    <option value="offline">始终离线</option>
                  </select>
                </label>
                <label>
                  System Prompt
                  <textarea
                    rows="6"
                    value={flow.system}
                    onChange={(e) => settings({ system: e.target.value })}
                  />
                </label>
                <label>
                  User Prompt
                  <textarea
                    rows="5"
                    value={flow.user}
                    onChange={(e) => settings({ user: e.target.value })}
                  />
                </label>
                <p>
                  保留一个 <code>{"{source}"}</code>{" "}
                  占位符。执行时替换为企业资料，程序自动追加 JSON
                  Schema。离线运行只展示预览。
                </p>
              </>
            )}
            {is("condition") && (
              <label>
                判断依据
                <select
                  value={n.metric}
                  onChange={(e) => patch({ metric: e.target.value })}
                >
                  <option value="count">当前企业数 ≥</option>
                  <option value="best_score">最高分 ≥</option>
                </select>
              </label>
            )}
            {n.index < 0 && (
              <label>
                {
                  {
                    condition: "比较阈值",
                    filter: "最低分",
                    limit: "保留数量（1–50）",
                    quality: "最低置信度（%）",
                  }[n.kind]
                }
                <input
                  type="number"
                  min={is("limit") ? 1 : 0}
                  max={is("limit") ? 50 : 100}
                  value={n.value}
                  onChange={(e) => patch({ value: Number(e.target.value) })}
                />
              </label>
            )}
            {!is("human_review") &&
              (is("condition") ? ["yes", "no"] : ["next"]).map((port) => (
                <label key={port}>
                  {
                    { yes: "满足时前往", no: "不满足时前往", next: "下一节点" }[
                      port
                    ]
                  }
                  <select
                    value={
                      flow.edges.find(
                        (e) => e.source === n.id && e.port === port,
                      )?.target || ""
                    }
                    onChange={(e) => connect(n.id, port, e.target.value)}
                  >
                    <option value="">未连接</option>
                    {nodes
                      .filter((x) => x.id !== n.id && x.index !== 0)
                      .map((x, i) => (
                        <option value={x.id} key={x.id}>
                          {nodes.indexOf(x) + 1} · {x.title}
                          {x.index < 0 ? " / " + x.hint : ""}
                        </option>
                      ))}
                  </select>
                </label>
              ))}
            <div className="mini">
              <h4>输入</h4>
              <p>{n.inputs}</p>
              <h4>输出</h4>
              <p>{n.outputs}</p>
            </div>
            <button className="sourceLink" onClick={() => T("源码")}>
              <SquareCode />
              graph.py : {n.line}
              <ChevronRight />
            </button>
          </>
        )}
        {tab === "输入输出" && (
          <>
            <h4>读取的数据</h4>
            <p>{n.inputs}</p>
            <h4>写入的数据</h4>
            <p>{n.outputs}</p>
            <h4>当前节点参数</h4>
            <Json
              value={{
                ...flow.nodes.find((x) => x.id === n.id),
                ...(is("search") ? { max_results: flow.max_results } : {}),
                ...(is("extract") ? { model_policy: flow.model_policy } : {}),
                routes: flow.edges.filter((e) => e.source === n.id),
              }}
            />
            <p>测试后在运行监控中查看实际输入与输出。</p>
          </>
        )}
        {tab === "源码" && (
          <>
            <h4>src/lead_agent/agents/lead_discovery/graph.py · 第 {n.line} 行</h4>
            <Json value={n.code} />
          </>
        )}
      </div>
    </aside>
  );
}

export function Designer({
  graph,
  book,
  flow,
  change,
  dirty,
  api,
  update,
  launch,
  fail,
}) {
  const [id, S] = useState("validate_input"),
    [saving, L] = useState(false),
    [message, msg] = useState(""),
    [fit, Fit] = useState(0);
  const nodes = metadata(graph, book, flow),
    n = nodes.find((x) => x.id === id) || nodes[0],
    latest = book.history[0];
  const draft = dirty || !!book.draft;
  const picker = useRef(null);
  const [location, setLocation] = useState(null);
  function openPicker(point = null) {
    if (saving) return;
    setLocation(point);
    picker.current.showModal();
  }
  function edit(f) {
    msg("");
    change(f);
  }
  function connect(source, port, target) {
    const edges = flow.edges.filter(
      (e) => e.source !== source || e.port !== port,
    );
    if (target) edges.push({ source, port, target });
    edit({ ...flow, edges });
  }
  function remove(node) {
    const forward = flow.edges.find(
      (e) => e.source === node.id && e.port !== "yes",
    )?.target;
    // 删除示例条件时，同时清理只属于该条件、且仍直达同一合流点的配套筛选。
    const paired = "filter_" + node.id.slice(-7);
    const removePair =
      node.kind === "condition" &&
      flow.edges.some(
        (e) => e.source === node.id && e.port === "yes" && e.target === paired,
      ) &&
      flow.edges.filter((e) => e.target === paired).length === 1 &&
      flow.edges.some((e) => e.source === paired && e.target === forward);
    const keep = (id) => id !== node.id && !(removePair && id === paired);
    const edges = flow.edges
      .filter((e) => keep(e.source))
      .flatMap((e) =>
        e.target !== node.id ? [e] : forward ? [{ ...e, target: forward }] : [],
      );
    S("score");
    edit(
      arrange({
        ...flow,
        nodes: flow.nodes.filter((x) => keep(x.id)),
        edges,
      }),
    );
  }
  function add(kind, position) {
    if (saving) return;
    if (nodes.length + (kind === "condition" ? 2 : 1) > 22) {
      fail(Error("单个流程最多 22 个节点"));
      return;
    }
    const anchor = kind === "quality" ? "extract" : "score";
    const old = flow.edges.find(
      (e) => e.source === anchor && e.port === "next",
    );
    const key = kind + "_" + crypto.randomUUID().slice(0, 7);
    const node = {
      kind,
      id: key,
      value: { condition: 2, filter: 96, quality: 80, limit: 1 }[kind],
      metric: "count",
      x: 0,
      y: 0,
      ...position,
    };
    const f = {
      ...flow,
      nodes: [...flow.nodes, node],
      edges: flow.edges.filter((e) => e !== old),
    };
    f.edges.push({ source: anchor, port: "next", target: key });
    if (kind === "condition") {
      const branch = {
        ...node,
        id: "filter_" + key.slice(-7),
        kind: "filter",
        value: 96,
        x: node.x + 290,
      };
      f.nodes.push(branch);
      f.edges.push({ source: key, port: "yes", target: branch.id });
      if (old)
        f.edges.push(
          { source: key, port: "no", target: old.target },
          { source: branch.id, port: "next", target: old.target },
        );
    } else if (old)
      f.edges.push({ source: key, port: "next", target: old.target });
    // 指定落点时避免新节点盖住已有节点，优先向下寻找空位。
    if (position) {
      const placed = [...flow.nodes];
      for (const item of f.nodes.slice(flow.nodes.length)) {
        while (
          placed.some(
            (p) => Math.abs(p.x - item.x) < 254 && Math.abs(p.y - item.y) < 144,
          )
        )
          item.y += 160;
        placed.push(item);
      }
    }
    S(key);
    edit(position ? f : arrange(f));
    msg(
      kind === "condition"
        ? "已添加条件和示例筛选，可分别修改两条路径。"
        : "已接入流程，可拖动节点或修改出口。",
    );
  }
  async function action(type) {
    if (saving) return;
    if (
      type === "publish" &&
      !confirm(
        "将发布 V" +
          (latest.version + 1) +
          "，当前租户之后提交的业务任务将使用该版本。确认发布？",
      )
    )
      return;
    L(true);
    msg("");
    try {
      const result = await api("workflow/" + type, {
        flow,
        revision: book.revision,
      });
      if (type === "validate") {
        launch(flow, draft ? 0 : latest.version);
        return;
      }
      update({ ...book, ...result });
      msg(
        type === "draft"
          ? "草稿已保存，不影响业务任务。"
          : "已发布 V" + result.history[0].version,
      );
    } catch (e) {
      fail(e);
    } finally {
      L(false);
    }
  }
  function restore(v) {
    if (!v) return;
    const f =
      v === "reset"
        ? (book.draft || latest).flow
        : book.history.find((h) => h.version === +v).flow;
    if (dirty && !confirm("放弃尚未保存的编辑内容？")) return;
    msg("");
    if (v === "reset") update(book);
    else edit(f);
    S("validate_input");
    Fit((x) => x + 1);
  }
  return (
    <>
      <div className="title designTitle" inert={saving}>
        <div>
          <div className="heading">
            <h2>{book.title}</h2>
            <span className="tag COMPLETED">已发布 V{latest.version}</span>
            {draft && (
              <span className="tag WAITING_REVIEW">
                {dirty ? "未保存" : "草稿"}
              </span>
            )}
          </div>
          <div className="sub">
            <code>{book.code}</code>
            <span>{nodes.length} 个节点</span>
            <span>搜索企业 · 提取事实 · 评分审核</span>
          </div>
        </div>
        <div className="buttons">
          <select
            aria-label="版本记录"
            value=""
            onChange={(e) => restore(e.target.value)}
          >
            <option value="">版本记录</option>
            <option value="reset">重新载入已保存内容</option>
            {book.history.map((v) => (
              <option key={v.version} value={v.version}>
                载入 V{v.version} 为草稿
              </option>
            ))}
          </select>
          <button
            className="outline"
            disabled={saving || !dirty}
            onClick={() => action("draft")}
          >
            <Save />
            保存草稿
          </button>
          <button
            className="outline"
            disabled={saving || !draft}
            onClick={() => action("publish")}
          >
            <UploadCloud />
            发布
          </button>
          <button
            className="primary"
            disabled={saving}
            onClick={() => action("validate")}
          >
            <Play />
            测试运行
          </button>
        </div>
      </div>
      <main className="workspace designer" inert={saving}>
        <div className="canvas">
          <div className="palette">
            <button
              className="openPicker"
              draggable
              disabled={saving}
              onDragStart={(e) =>
                e.dataTransfer.setData("application/workflow", "picker")
              }
              onClick={() => openPicker()}
              aria-haspopup="dialog"
            >
              <Plus />
              添加节点
            </button>
            {Object.keys(customIcons).map((k) => {
              const Icon = customIcons[k];
              return (
                <button
                  key={k}
                  disabled={saving}
                  draggable
                  onDragStart={(e) =>
                    e.dataTransfer.setData("application/workflow", k)
                  }
                  onClick={() => add(k)}
                >
                  <Icon />
                  {book.rules[k].title}
                </button>
              );
            })}
            <button
              title="自动布局"
              onClick={() => {
                edit(arrange(flow));
                Fit((x) => x + 1);
              }}
            >
              <LayoutGrid />
              布局
            </button>
          </div>
          <dialog
            ref={picker}
            className="nodePicker"
            aria-labelledby="pickerHeading"
            onClick={(e) => {
              if (e.target === e.currentTarget) picker.current.close();
            }}
          >
            <div>
              <div className="row">
                <h2 id="pickerHeading">添加节点</h2>
                <button
                  aria-label="关闭"
                  onClick={() => picker.current.close()}
                >
                  <X />
                </button>
              </div>
              <p>
                {location
                  ? "节点将放在所选位置附近，自动连接到对应步骤。"
                  : "选择节点后自动连接并排版，可在右侧修改参数。"}
              </p>
              {Object.entries(customIcons).map(([kind, Icon]) => (
                <button
                  className="pickRule"
                  key={kind}
                  aria-label={book.rules[kind].title}
                  onClick={() => {
                    picker.current.close();
                    add(kind, location);
                  }}
                >
                  <Icon />
                  <span>
                    <strong>{book.rules[kind].title}</strong>
                    <small>
                      {
                        {
                          condition:
                            "评分后按企业数或最高分分流，同时添加示例分数筛选。",
                          limit: "评分后按分数排序，默认保留前 1 家。",
                          filter: "评分后仅保留达到最低分的企业，默认 96 分。",
                          quality: "提取事实后筛选证据置信度，默认至少 80%。",
                        }[kind]
                      }
                    </small>
                  </span>
                  <Plus />
                </button>
              ))}
            </div>
          </dialog>
          <ReactFlowProvider>
            <Canvas
              fitKey={fit}
              flow={flow}
              nodes={nodes}
              change={saving ? undefined : edit}
              add={add}
              openPicker={openPicker}
              selected={n.id}
              choose={S}
            />
          </ReactFlowProvider>
          <footer>
            <Info />
            {message || "双击或右键空白处添加节点，也可拖入上方节点。"}
            <button onClick={() => restore("reset")}>
              <RotateCcw />
              还原
            </button>
          </footer>
        </div>
        <Configure
          key={n.id}
          graph={graph}
          flow={flow}
          node={n}
          nodes={nodes}
          change={edit}
          remove={remove}
          connect={connect}
        />
      </main>
    </>
  );
}
