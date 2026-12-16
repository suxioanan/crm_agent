import React, { useState, useEffect } from "react";
import { Plus, Save, ChevronRight } from "lucide-react";
import "./resources.css";

const sections = {
  model: "模型管理",
  prompt: "Prompt 管理",
  knowledge: "知识库",
  suite: "评测集",
  reports: "评测报告",
  usage: "Token 与成本",
};
const defs = {
  model: {
    connection: ["模型连接", "default"],
    input_price: ["输入单价（元 / 百万 Token）", "unknown"],
    output_price: ["输出单价（元 / 百万 Token）", "unknown"],
  },
  prompt: {
    system: ["系统提示词", "仅依据输入资料总结采购需求和证据，缺失信息留空。"],
    user: [
      "用户提示词 · {{input}} 代表节点输入",
      "请分析以下客户沟通记录。\n{{input}}",
    ],
  },
  knowledge: {
    text: [
      "知识正文 · 用空行区分段落",
      "试点验收需要客户确认温度目标和验收时间。\n\n报价前需要核实采购数量与交付范围。",
    ],
  },
  suite: {
    cases: [
      "JSON 样本 · inputs 对应工作流的开始变量",
      JSON.stringify(
        [
          { inputs: { message: "crm" }, expected: "CRM", match: "exact" },
          {
            inputs: { message: "agent" },
            expected: "AGENT",
            match: "contains",
          },
        ],
        null,
        2,
      ),
    ],
  },
};
const initial = (kind) => ({
  kind,
  title: "",
  body: Object.fromEntries(
    Object.entries(defs[kind]).map(([k, v]) => [k, v[1]]),
  ),
});
const price = (v) => (v == null ? "未知" : "¥" + Number(v).toFixed(6));
export default function Resources({ api, fail, unsaved }) {
  const [kind, K] = useState("model"),
    [data, D] = useState(),
    [item, I] = useState(initial("model")),
    [dirty, T] = useState(false),
    [notice, N] = useState(""),
    [reports, R] = useState([]),
    [busy, B] = useState(false);
  async function refresh() {
    const [lib, rows] = await Promise.all([
      api("studio-assets"),
      api("evaluations"),
    ]);
    D(lib);
    R(rows);
  }
  useEffect(() => {
    refresh().catch(fail);
  }, []);
  useEffect(() => {
    unsaved.current = dirty;
    function warn(e) {
      e.preventDefault();
      e.returnValue = true;
    }
    if (dirty) window.addEventListener("beforeunload", warn);
    return () => {
      unsaved.current = false;
      window.removeEventListener("beforeunload", warn);
    };
  }, [dirty]);
  useEffect(() => {
    if (kind !== "reports") return;
    const tick = setInterval(
      () => api("evaluations").then(R).catch(fail),
      3500,
    );
    return () => clearInterval(tick);
  }, [kind]);
  if (!data)
    return <div className="empty">正在读取资源，请确认已启动新版 API。</div>;
  const list = data.assets.filter((a) => a.kind === kind);
  const latest = (a) =>
    data.assets.find((x) => x.asset_id === a?.asset_id)?.version || 0;
  function open(k, a) {
    if (dirty && !confirm("放弃尚未保存的编辑？")) return;
    T(false);
    K(k);
    N("");
    I(a ? { ...a, baseVersion: latest(a) } : defs[k] ? initial(k) : null);
  }
  async function act(probe) {
    if (
      !probe &&
      item.version &&
      item.version !== item.baseVersion &&
      !confirm("这是历史版本，确认以它为基础生成新版本？")
    )
      return;
    if (probe && !confirm("发送一条真实模型测试请求，可能产生费用。继续？"))
      return;
    B(true);
    N("");
    try {
      if (probe) {
        const v = await api("model-probe/" + item.ref, {});
        N("连接成功 · " + v.mode + " · " + v.answer);
      } else {
        const v = await api("studio-assets/" + (item.asset_id || "new"), {
          kind,
          title: item.title,
          version: item.baseVersion ?? item.version ?? 0,
          body: item.body,
        });
        I({ ...v, baseVersion: v.version });
        T(false);
        N("已保存 V" + v.version + "，历史引用保持不变。");
      }
      await refresh();
    } catch (e) {
      N(e.message);
    } finally {
      B(false);
    }
  }
  const batches = reports.reduce((map, r) => {
    (map[r.batch] ??= []).push(r);
    return map;
  }, Object.create(null));
  return (
    <main className="resPage">
      <div className="row">
        <div>
          <h2>资源与评测</h2>
          <p>工作流使用指定版本。编辑后保存为新版本，已有流程保持原引用。</p>
        </div>
        <button
          className="outline"
          disabled={busy}
          onClick={() => refresh().catch(fail)}
        >
          刷新
        </button>
      </div>
      <div className="resTabs">
        {Object.entries(sections).map(([k, t]) => (
          <button
            disabled={busy}
            key={k}
            className={k === kind ? "primary" : "outline"}
            onClick={() =>
              open(
                k,
                data.assets.find((a) => a.kind === k),
              )
            }
          >
            {t}
          </button>
        ))}
      </div>
      {kind === "usage" ? (
        <section>
          <h3>通用工作流与模型连接测试</h3>
          <p>
            按供应商返回的用量与所选模型版本单价估算。未计价的调用不纳入已知成本，离线样本不产生费用。
          </p>
          <table>
            <thead>
              <tr>
                {[
                  "模型",
                  "调用",
                  "失败",
                  "已知输入",
                  "已知输出",
                  "已知成本",
                  "未计价",
                ].map((t) => (
                  <th key={t}>{t}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.summary.map((s) => (
                <tr key={s.model}>
                  <td>{s.model}</td>
                  <td>{s.calls}</td>
                  <td>{s.failed}</td>
                  <td>{s.tokens_in ?? "未知"}</td>
                  <td>{s.tokens_out ?? "未知"}</td>
                  <td>{price(s.cost)}</td>
                  <td>{s.unpriced}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {data.legacy?.length > 0 && (
            <>
              <h4>线索编排 · 原业务记录未绑定单价</h4>
              {data.legacy.map((l) => (
                <p key={l.model}>
                  {l.model} · {l.calls} 次调用 · 已知输入{" "}
                  {l.tokens_in ?? "未知"} / 输出 {l.tokens_out ?? "未知"} Token
                </p>
              ))}
            </>
          )}
          <h4>最近 100 次调用</h4>
          {!data.usage.length && <p>暂无真实调用记录。</p>}
          {data.usage.map((u) => (
            <div className="resLine" key={u.id}>
              <span>{new Date(u.created).toLocaleString()}</span>
              <b>{u.model}</b>
              <code title={u.job_id}>
                {u.job_id.slice(0, 12)} · {u.node}
              </code>
              <span>
                {u.status} · {u.duration_ms} ms
              </span>
              <span>
                {u.input_tokens ?? "?"} / {u.output_tokens ?? "?"} Token
              </span>
              <span>{price(u.cost)}</span>
            </div>
          ))}
        </section>
      ) : kind === "reports" ? (
        <section>
          <h3>批次评测</h3>
          <p>
            在工作流中点击“运行 Vn”，选择评测集。展示最近 500
            次运行中的评测样本，按预期文本精确或包含匹配。
          </p>
          {!reports.length && (
            <p>暂无评测。可使用“文本标准化”模板与默认评测集体验。</p>
          )}
          {Object.entries(batches).map(([batch, rows]) => {
            const ok = rows.filter((r) => r.passed).length;
            const suite = data.assets.find((a) => a.ref === rows[0].suite);
            const total =
              rows[0].total ||
              (suite ? JSON.parse(suite.body.cases).length : null);
            const finished = rows.filter((r) =>
              ["COMPLETED", "FAILED", "EXPIRED"].includes(r.status),
            ).length;
            const progress =
              !total || rows.length !== total
                ? "样本不全，不计算通过率"
                : finished < total
                  ? "已结束 " + finished + " / " + total
                  : Math.round((100 * ok) / total) + "%";
            return (
              <article key={batch}>
                <h4>
                  {rows[0].title} · V{rows[0].version}　{suite?.title}
                  　通过 {ok} / {total || "?"}　{progress}
                </h4>
                <p>
                  {new Date(rows[0].created).toLocaleString()} ·{" "}
                  {batch.slice(0, 8)} ·{" "}
                  {rows[0].external ? "已启用外部调用" : "离线模拟"}
                </p>
                {rows.map((r) => (
                  <details key={r.id}>
                    <summary>
                      样本 {r.index}　
                      {r.status === "COMPLETED"
                        ? r.passed
                          ? "通过"
                          : "不符合预期"
                        : r.status}
                      　{r.match === "exact" ? "精确" : "包含"}　
                      {r.expected.slice(0, 70)}
                    </summary>
                    <pre>
                      预期　{r.expected}
                      {"\n"}实际　{r.actual}
                      {"\n"}运行　{r.id}
                    </pre>
                  </details>
                ))}
              </article>
            );
          })}
        </section>
      ) : (
        <div className="resGrid" inert={busy}>
          <section>
            <button
              className="primary"
              disabled={busy}
              onClick={() => open(kind)}
            >
              <Plus />
              新建{sections[kind].replace("管理", "")}
            </button>
            {list.map((a) => (
              <button
                className={"resEntry " + (a.ref === item.ref ? "active" : "")}
                disabled={busy}
                onClick={() => open(kind, a)}
                key={a.ref}
              >
                <strong>{a.title}</strong> V{a.version}
                <ChevronRight />
              </button>
            ))}
          </section>
          <section>
            <div className="row">
              <h3>{item.ref ? "查看 V" + item.version : "新建资源"}</h3>
              <div className="buttons">
                {kind === "model" && item.ref && (
                  <button
                    className="outline"
                    disabled={dirty || busy}
                    onClick={() => act(true)}
                  >
                    测试连接
                  </button>
                )}
                <button
                  disabled={!item.title.trim() || busy}
                  className="primary"
                  onClick={() => act(false)}
                >
                  <Save />
                  保存为新版本
                </button>
              </div>
            </div>
            {kind === "model" && (
              <p>
                默认模型 · {data.default || "未启用"}。模型连接由服务端
                STUDIO_MODEL_CONNECTIONS 登记，不在页面输入密钥。价格未知时保留
                unknown。
              </p>
            )}
            {kind === "suite" && (
              <p>
                每批 1 至 30 条。exact 表示完全相同，contains
                表示包含预期内容。请勿填写真实凭据。
              </p>
            )}
            {notice && <div className="notice">{notice}</div>}
            <label>
              名称
              <input
                maxLength={100}
                value={item.title}
                onChange={(e) => {
                  T(true);
                  I({ ...item, title: e.target.value });
                }}
              />
            </label>
            {Object.entries(defs[kind]).map(([key, [title]]) => {
              const props = {
                value: item.body[key],
                onChange: (e) => {
                  T(true);
                  I({ ...item, body: { ...item.body, [key]: e.target.value } });
                },
              };
              return (
                <label key={key}>
                  {title}
                  {key === "connection" ? (
                    <select {...props}>
                      {data.connections.map((v) => (
                        <option key={v} value={v}>
                          {v === "default" ? "服务端默认" : v}
                        </option>
                      ))}
                    </select>
                  ) : kind === "model" ? (
                    <input {...props} />
                  ) : (
                    <textarea {...props} rows={kind === "prompt" ? 5 : 13} />
                  )}
                </label>
              );
            })}
          </section>
        </div>
      )}
    </main>
  );
}
