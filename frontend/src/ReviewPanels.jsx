import React from "react";

export function Rubric({ scale }) {
  if (!scale) return null;
  return (
    <details className="cos-scale">
      <summary>查看六维评分依据</summary>
      {Object.entries(scale).map(([code, d]) => (
        <details key={code}>
          <summary>
            {code} · {d.title}
          </summary>
          <p>{d.question}</p>
          {d.scale ? (
            <ol start={0}>
              {d.scale.map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ol>
          ) : (
            <p>没有固定分档。仅合并带本轮证据的已核实分数。</p>
          )}
        </details>
      ))}
    </details>
  );
}

function Scores({ value, run }) {
  const rows = run.state?.context?.evidence || [],
    scale = run.graph.rubric;
  return (
    <>
      <b>
        总分　
        {value.total == null ? "存在未评分项，不合计" : value.total + " / 30"}
      </b>
      {value.dimensions.map((d) => (
        <details className="cos-score" key={d.key}>
          <summary>
            {d.key}　{scale[d.key].title}　
            {d.score == null ? "未评分" : d.score + " / 5"}
          </summary>
          <p>{d.reason}</p>
          {d.score != null && scale[d.key].scale && (
            <b>{scale[d.key].scale[d.score]}</b>
          )}
          {d.evidence_ids.map((key) => {
            const e = rows.find((x) => x.id === key);
            return e ? (
              <blockquote key={key}>
                {e.speaker}　{e.quote}
                <small>
                  {e.source} · {e.locator} · V{e.version}
                </small>
              </blockquote>
            ) : null;
          })}
        </details>
      ))}
      <Rubric scale={scale} />
    </>
  );
}
function Gap({ g }) {
  return (
    <section className="cos-gap">
      <strong>
        {g.number ? g.number + " · " : ""}
        {g.dimension}　{g.title}{" "}
        {g.state === "closed" ? "· 已关闭" : g.is_primary ? "· 主 GAP" : ""}
      </strong>
      <p>{g.reason}</p>
      <p>目标　{g.target}</p>
      <p>通过条件　{g.criteria}</p>
      {g.plan && (
        <details>
          <summary>计划 · {g.plan.title}</summary>
          <p>{g.plan.target}</p>
          <p>完成条件　{g.plan.criteria}</p>
          <p>备选方案　{g.plan.fallback || "未提供"}</p>
        </details>
      )}
    </section>
  );
}
const labels = {
  ready_for_confirmation: "待人工确认",
  needs_evidence: "需要补证",
  conflict: "证据冲突",
  deferred: "暂缓",
};
function EvidenceAudit({ audit: a, run }) {
  if (!a) return null;
  const rows = run.state?.context?.evidence || [];
  return (
    <section className="cos-gap">
      <strong>
        证据核查 · {a.count} 条（含历史 {a.history} 条）
      </strong>
      <p>
        {a.first.slice(0, 10)} 至 {a.last.slice(0, 10)} ·{" "}
        {a.sources.join(" / ")}
      </p>
      {a.holds.map((t, i) => (
        <div className="pp-warn" key={i}>
          暂停确认 · {t}
        </div>
      ))}
      {Object.entries({
        conflicts: "前后冲突",
        followups: "待跟进",
        risks: "待核实风险",
        alerts: "覆盖提示",
        excluded: "排除与暂缓定档原因",
      }).map(
        ([key, title]) =>
          a[key]?.length > 0 && (
            <details
              key={key}
              open={["conflicts", "followups", "alerts"].includes(key)}
            >
              <summary>
                {title} · {a[key].length}
              </summary>
              {a[key].map((v, i) => (
                <p key={i}>{v}</p>
              ))}
            </details>
          ),
      )}
      <details>
        <summary>按时间追溯原文 · 最新在前</summary>
        {rows.map((e, i) => (
          <blockquote key={e.id}>
            <b>
              E{i + 1} · {e.speaker || "发言人未标注"}
            </b>{" "}
            {e.quote}
            <small>
              {e.occurred_at} · {e.role} · {e.locator}
            </small>
          </blockquote>
        ))}
      </details>
    </section>
  );
}
export function ReviewPanels({ value: v, run }) {
  return (
    <>
      <h3>{v.title}</h3>
      {v.opportunity && (
        <p>
          {v.opportunity.customer_name} · {v.opportunity.name} ·{" "}
          {v.opportunity.stage_key}
        </p>
      )}
      {v.contact && <p>主攻联系人　{v.contact.name}</p>}
      <EvidenceAudit audit={v.audit} run={run} />
      {v.review?.outcome && (
        <section className="cos-gap">
          <strong>{labels[v.review.outcome]}</strong>
          <p>{v.review.summary}</p>
          {v.review.missing?.map((item, i) => (
            <div className="pp-warn" key={i}>
              {item}
            </div>
          ))}
        </section>
      )}
      {v.dimensions && <Scores value={v} run={run} />}
      {v.gaps && (
        <>
          <h4>{v.gaps.length} 条差距</h4>
          {!v.gaps.length && v.audit && (
            <p>
              本轮没有可开放的业务差距。请先核查上方提示，补齐证据后重新分析。
            </p>
          )}
          {v.gaps.map((g, i) => (
            <Gap key={i} g={{ ...g, number: g.number || i + 1 }} />
          ))}
        </>
      )}
      {v.gap && <Gap g={v.gap} />}
      {v.task && (
        <div className="cos-gap">
          <b>
            {v.task.title} · V{v.task.source_revision}
          </b>
          <p>{v.task.snapshot.target}</p>
          <p>任务通过条件　{v.task.snapshot.criteria}</p>
        </div>
      )}
      {v.evidence?.map((e) => (
        <blockquote key={e.id}>
          {e.speaker}　{e.quote}
          <small>
            {e.source} · {e.occurred_at}
          </small>
        </blockquote>
      ))}
      <details>
        <summary>查看完整快照</summary>
        <pre>{JSON.stringify(v, null, 2)}</pre>
      </details>
    </>
  );
}
