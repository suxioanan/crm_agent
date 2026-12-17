import React, { useState } from "react";
import {
  Check,
  Hourglass,
  ChevronRight,
  X,
  ArrowRight,
  Copy,
  Code2,
  Building2,
  Braces,
} from "lucide-react";
import { icons, fmt } from "./nodes";
export function Json({ value }) {
  const [copied, set] = useState(false);
  const s = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  if (!s) return <div className="empty">当前步骤还没有记录</div>;
  return (
    <div className="code">
      <button
        title="复制内容"
        onClick={async () => {
          await navigator.clipboard.writeText(s);
          set(true);
          setTimeout(() => set(false), 1200);
        }}
      >
        {copied ? <Check /> : <Copy />}
      </button>
      <pre>{s}</pre>
    </div>
  );
}

function Review({ items, decide, locked, readOnly }) {
  if (!items.length) return <p>本次没有匹配的企业，无须人工审核。</p>;
  return (
    <>
      <div className="row">
        <h4>企业候选</h4>
        <small>
          {items.filter((x) => x.review_status !== "PENDING").length} /{" "}
          {items.length} 已审核
        </small>
      </div>
      {items.map((item) => {
        const c = item.candidate,
          pending = item.review_status === "PENDING";
        return (
          <section className="review" key={item.item_id}>
            <div className="row">
              <b>{c.company_name}</b>
              <strong className="score">
                {item.score.score} <small>分</small>
              </strong>
            </div>
            <div className="meta">
              <Building2 />
              {c.location}　·　{c.industry.join(" / ")}
            </div>
            <p>{c.business_signals.join("；")}</p>
            <details>
              <summary>来源证据与评分依据</summary>
              {c.evidence.map((e, i) => (
                <p key={i}>
                  {e.title}
                  <br />
                  {e.summary}
                  <br />
                  {e.source_url}
                </p>
              ))}
              <p>{item.score.reasons.join(" · ")}</p>
            </details>
            {pending && readOnly ? (
              <p>等待业务系统审核</p>
            ) : pending ? (
              <div className="actions">
                <button
                  disabled={locked}
                  onClick={() => decide(item, "rejected")}
                >
                  <X />
                  拒绝
                </button>
                <button
                  className="primary"
                  disabled={locked}
                  onClick={() => decide(item, "approved")}
                >
                  <Check />
                  通过
                </button>
              </div>
            ) : (
              <div className="outcome">
                {item.review_status === "APPROVED"
                  ? (readOnly ? "已通过 · CRM " : "已通过 · 模拟 CRM ") +
                    (item.crm_record_id || "待同步")
                  : {
                      REJECTED: "已拒绝",
                      NEED_MORE_DATA: "等待补充资料",
                      MERGE_DUPLICATE: "等待确认合并",
                      MERGED: "已合并",
                    }[item.review_status] || item.review_status}
              </div>
            )}
          </section>
        );
      })}
    </>
  );
}

export default function Inspector({
  graph,
  id,
  events,
  run,
  decide,
  locked,
  replay,
}) {
  const n = graph.nodes.find((n) => n.id === id);
  const index = graph.nodes.indexOf(n),
    Icon = n.Icon || icons[index];
  const list = events.filter((e) => e.node === id);
  const input = list.findLast((e) => e.kind === "start")?.input;
  const last = list.at(-1),
    calls = last?.calls || [];
  const human = id === "human_review",
    extract = id === "extract";
  const tabs = ["概览", "输入", "输出", ...(extract ? ["Prompt"] : []), "源码"];
  const [tab, set] = useState("概览");
  return (
    <aside>
      <div className="inspectHead">
        <i className={"icon c" + (index + 1)}>
          <Icon />
        </i>
        <div>
          <h3>
            {String(index + 1).padStart(2, "0")}　{n.title}
          </h3>
          <code>{n.id}</code>
        </div>
        {last?.ms != null && <small>{fmt(last.ms)}</small>}
      </div>
      <div className="tabs">
        {tabs.map((x) => (
          <button
            key={x}
            className={tab === x ? "on" : ""}
            onClick={() => set(x)}
          >
            {x}
          </button>
        ))}
      </div>
      <div className="scroll" key={tab}>
        {last?.error && <p className="error">执行失败 · {last.error}</p>}
        {tab === "概览" && (
          <>
            {human && last?.kind === "pause" && !replay ? (
              <div className="notice">
                <Hourglass />
                {run.task.execution_mode === "debug"
                  ? "全部候选审核后，Worker 将恢复工作流。"
                  : "业务任务只读，请在业务系统中审核。"}
              </div>
            ) : (
              <>
                <h4>处理逻辑</h4>
                <p>{n.logic}</p>
              </>
            )}
            {human && !replay && last && last.kind !== "start" && (
              <Review
                readOnly={run.task.execution_mode !== "debug"}
                items={run.items}
                decide={decide}
                locked={locked}
              />
            )}
            {replay && human && (
              <>
                <h4>回放快照</h4>
                <Json value={last?.output} />
              </>
            )}
            {!human && (
              <>
                <div className="mini">
                  <b>条件分支</b>
                  <p>
                    {n.kind === "condition"
                      ? last?.output?.branch_decision
                        ? "实际值 " +
                          last.output.branch_decision.value +
                          " · " +
                          (last.output.branch_decision.port === "yes"
                            ? "满足"
                            : "不满足")
                        : "该条件尚未执行"
                      : "任务取消时提前结束，否则继续下一节点。"}
                  </p>
                </div>
                {extract && (
                  <button className="wide" onClick={() => set("Prompt")}>
                    <Braces />
                    查看提示词与模型响应
                    <ArrowRight />
                  </button>
                )}
                <h4>本步输出</h4>
                <Json value={last?.output} />
              </>
            )}
            <button className="sourceLink" onClick={() => set("源码")}>
              <Code2 />
              graph.py : {n.line}
              <ChevronRight />
            </button>
          </>
        )}
        {tab === "输入" && (
          <>
            <h4>进入节点时的完整状态</h4>
            <Json value={input} />
          </>
        )}
        {tab === "输出" && (
          <>
            <h4>
              {last?.kind === "pause"
                ? "暂停时返回的数据"
                : "本次节点更新的字段"}
            </h4>
            <Json value={last?.output} />
          </>
        )}
        {tab === "源码" && (
          <>
            <h4>src/lead_agent/agents/lead_discovery/graph.py · 第 {n.line} 行</h4>
            <Json value={n.code} />
          </>
        )}
        {tab === "Prompt" && (
          <>
            {!calls.length && <p>本次未记录模型请求。</p>}
            {calls.map((x, i) => (
              <details key={i} open={i === 0} className="prompt">
                <summary>
                  样本 {i + 1} · {x.preview ? "预览，未发送" : x.model}
                </summary>
                <h4>System Prompt</h4>
                <Json value={x.system} />
                <h4>User Prompt</h4>
                <Json value={x.user} />
                {!x.preview && (
                  <>
                    <h4>模型返回原文</h4>
                    <Json value={x.response ?? "此记录未保存原文"} />
                    <h4>校验后的结构化输出</h4>
                    <p>
                      {x.input_tokens ?? "未知"} 输入 Token ·{" "}
                      {x.output_tokens ?? "未知"} 输出 Token · {fmt(x.ms)}
                    </p>
                    <Json value={x.output} />
                  </>
                )}
              </details>
            ))}
          </>
        )}
      </div>
    </aside>
  );
}
