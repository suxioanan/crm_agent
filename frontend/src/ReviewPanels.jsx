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

const levels = {
  A: "角色已核实的直接证据",
  B: "直接沟通，角色待核实",
  C: "销售侧或间接材料",
  D: "已替代或有争议",
};
const roleName = (r) =>
  ({ supporter: "支持者", power_supporter: "权力支持者" })[r] || "仅识别职能";
function Verification({ v, run }) {
  if (!v) return null;
  const rows = run.state?.context?.evidence || [];
  const row = (ref) => rows[Number(ref.slice(1)) - 1];
  return (
    <section className="role-audit">
      <h4>六维评分对照</h4>
      <table>
        <thead>
          <tr>
            <th>维度</th>
            <th>已核实</th>
            <th>待核实</th>
          </tr>
        </thead>
        <tbody>
          {["P1", "P2", "V1", "V2", "C1", "C2"].map((d) => (
            <tr key={d}>
              <td>
                {d} {run.graph.rubric[d].title}
              </td>
              <td>{v.verified[d] ?? "—"}</td>
              <td>
                {v.pending[d]
                  ? v.pending[d].score + " 分 · " + v.pending[d].ref
                  : "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p>— 表示没有对应分值。待核实分不计总分，不会生成差距或任务。</p>
      {Object.entries(v.pending)
        .filter(([, x]) => x)
        .map(([d, x]) => (
          <details key={d} open>
            <summary>
              {d} 待核实 {x.score} 分 · 建议 {x.proposal}
            </summary>
            <p>
              如果发言人是{roleName(x.required_role)}，可能符合「{x.reason}」。
              {x.check}。
            </p>
            <blockquote>
              {x.ref} · {row(x.ref)?.quote}
            </blockquote>
          </details>
        ))}
      <h4>业务角色建议 · {v.roles.length} 组</h4>
      {v.roles.map((p) => (
        <details key={p.key}>
          <summary>
            {p.key} · {roleName(p.role)} ·{" "}
            {[...new Set(p.actions.map((a) => a.function))].join("、")}
          </summary>
          <p>{p.contact_id || "联系人 UUID 尚未核实"}</p>
          {p.refs.map((ref) => (
            <blockquote key={ref}>
              {ref} · {row(ref)?.quote}
              <small>
                {p.actions
                  .filter((a) => a.ref === ref)
                  .map((a) => a.reason)
                  .join(" / ") || "候选评分引用"}
              </small>
            </blockquote>
          ))}
          <p>
            {p.role
              ? p.check
              : "职能线索不足以认定支持级别，可驳回或补充新证据。"}
          </p>
        </details>
      ))}
      {v.roles.length > 0 && (
        <p>
          在草稿操作中选择「复核业务角色」。请逐条核实同组引用确属同一联系人。确认后只重算本轮。
        </p>
      )}
      {v.decisions.map((x, i) => (
        <p key={i}>
          {x.key} · {x.outcome} · {x.reason}
        </p>
      ))}
      <h4>证据可信度</h4>
      {Object.entries(levels).map(([label, title]) => (
        <details key={label}>
          <summary>
            {label} · {title}（{v.counts[label] || 0}）
          </summary>
          {Object.entries(v.levels)
            .filter(([, t]) => t.level === label)
            .map(([ref, t]) => (
              <blockquote key={ref}>
                {ref} · {row(ref)?.quote}
                <small>
                  {t.reason} · V{t.version}
                </small>
              </blockquote>
            ))}
        </details>
      ))}
    </section>
  );
}
function Scores({ value, run }) {
  const rows = run.state?.context?.evidence || [],
    scale = run.graph.rubric;
  return (
    <>
      <b>
        已核实总分　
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
const identityLabels = {
  sales: "销售侧",
  exact: "唯一账号",
  confirmed: "人工确认",
  manual: "已填联系人",
  manual_role: "手工角色",
  candidate: "仅候选",
  profile: "同商机档案",
  outside: "未在有效期",
  unattributed: "无法分离发言人",
  unknown: "未匹配",
  conflict: "冲突",
};
const mediaLabels = {
  text: "文字",
  reply: "引用回复",
  voice: "语音转写",
  image: "图片识别",
  call: "通话转写",
  note: "跟进记录",
};
function Coverage({ audit: a }) {
  const m = a.memory;
  if (!m?.identity) return null;
  return (
    <>
      <p>
        <strong>有效评分 {a.scored_count} / 6</strong> · 本轮自动补入 {m.added}{" "}
        条
      </p>
      {m.profiles && (
        <details open>
          <summary>角色档案复用</summary>
          {!m.profiles.enabled ? (
            <p>未提供商机 UUID，本次仅在线程内核实。</p>
          ) : (
            <>
              {Object.entries({
                hits: "同商机自动复用",
                hints: "跨商机待核实",
                previous: "曾记录的候选依据",
                invalid: "撤销、过期或不适用",
              }).map(([k, label]) => (
                <details key={k}>
                  <summary>
                    {label} · {m.profiles[k].length} 条
                  </summary>
                  {m.profiles[k].map((r, i) => (
                    <p key={i}>
                      {r.ref} · {roleName(r.role)} · 来源商机{" "}
                      {r.origin.slice(0, 8)} · 档案 {r.profile_id.slice(0, 8)} V
                      {r.revision}
                      {r.contact_id && (
                        <small> · 历史联系人 {r.contact_id}</small>
                      )}
                    </p>
                  ))}
                </details>
              ))}
              <small>跨商机线索需在本项目重新确认。相同候选不重复建档。</small>
            </>
          )}
        </details>
      )}
      <details open>
        <summary>联系人与证据来源</summary>
        <p>
          {Object.entries(m.identity)
            .map(([k, n]) => (identityLabels[k] || k) + " " + n)
            .join(" · ")}
        </p>
        <p>
          {Object.entries(m.media)
            .map(([k, n]) => (mediaLabels[k] || k) + " " + n)
            .join(" · ")}
        </p>
        <p>
          重复 {m.duplicates} · 截止后 {m.after_cutoff} · 超出窗口 {m.truncated}
        </p>
        <small>
          匹配到联系人后仍需核实商机角色。候选和未生效的绑定不作为角色依据。
        </small>
        {m.mapping.length > 0 && (
          <details>
            <summary>逐条核对身份映射</summary>
            {m.mapping.map((r) => (
              <p key={r.ref}>
                {r.ref} · {identityLabels[r.status]} ·{" "}
                {r.contact_id?.slice(0, 8) || "待核实"} · {r.role}{" "}
                {r.basis.join(" / ")}
              </p>
            ))}
          </details>
        )}
      </details>
      {a.scored_count < 6 && (
        <details>
          <summary>各维还缺什么证据</summary>
          {Object.entries(a.missing_scores || {}).map(([k, v]) => (
            <p key={k}>
              <b>{k}</b>　{v}
            </p>
          ))}
        </details>
      )}
    </>
  );
}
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
      <Coverage audit={a} />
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
export function ReviewPanels({ value: v, run, chooseContact }) {
  return (
    <>
      <h3>{v.title}</h3>
      {v.opportunity && (
        <p>
          {v.opportunity.customer_name} · {v.opportunity.name} ·{" "}
          {v.opportunity.stage_key}
        </p>
      )}
      {run?.trigger === "yunke" && (
        <p>
          云客消息进度 · 第 {run.message_revision}{" "}
          批　请核对新增活动及复检结果。
        </p>
      )}
      {v.contact_review && (
        <section className="cos-gap">
          <strong>主攻核查 · {v.contact_review.reason}</strong>
          {chooseContact && v.as_of && <p>分析截止时间　{v.as_of}</p>}
          {chooseContact &&
            v.contact_review.candidates.some((c) => c.later) && (
              <p>
                截止日后登记的关系仅供查询。若缺少截止日当时的独立依据，请保留草稿。
              </p>
            )}
          {v.contact_review.basis && <p>{v.contact_review.basis}</p>}
          {v.contact_review.candidates.map((c) => (
            <details key={c.id}>
              <summary>
                {c.name} ·{" "}
                {
                  {
                    primary: "主攻关系",
                    participant: "商机参与人",
                    activity: "沟通活动",
                    plan: "计划联系人",
                  }[c.source]
                }
                {c.later ? " · 截止日后登记" : ""}
              </summary>
              <p>{c.id}</p>
              {chooseContact && !c.later && (
                <button type="button" onClick={() => chooseContact(c)}>
                  填入此候选人
                </button>
              )}
              <p>登记于 {new Date(c.registered_at).toLocaleString("zh-CN")}</p>
            </details>
          ))}
          {v.contact?.verified === false && (
            <p>
              选择“核实主攻联系人”，核对编号并补充独立依据。参与人和后补关系仅供查找。
            </p>
          )}
        </section>
      )}
      {v.delta && <CycleDelta d={v.delta} />}
      <Verification v={v.verification} run={run} />
      {v.contact && (
        <p>
          {v.contact.verified === false ? "待核实联系人" : "主攻联系人"}　
          {v.contact.name}
        </p>
      )}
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
      {v.prior_note && v.prior_note !== v.review?.summary && (
        <p>上次反馈　{v.prior_note}</p>
      )}
      {v.review?.verified_dates &&
        Object.entries(v.review.verified_dates).map(([event, dates]) => (
          <p key={event}>
            {event}日期　{dates.map((d) => d.normalized).join("、")}
          </p>
        ))}
      {v.evidence?.map((e) => (
        <blockquote key={e.id}>
          {e.speaker}　{e.quote}
          <small>
            {e.source} · {e.occurred_at} ·{" "}
            {{ sales: "销售", unknown: "未核实" }[e.role] || roleName(e.role)} ·
            V{e.version}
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

function CycleDelta({ d }) {
  if (!d.enabled)
    return (
      <div className="pp-warn">
        未指定商机 UUID，本次仅单轮分析，无法继承或保存周期记录。
      </div>
    );
  if (!d.revision)
    return (
      <section className="cos-gap">
        首次分析 · 确认后保存为本商机的周期基线。
      </section>
    );
  return (
    <section className="cos-gap">
      <strong>
        对比记录 #{d.revision} ·{" "}
        {d.unchanged ? "证据未变，复用已确认结果" : "重新核查"}
      </strong>
      <p>
        合并历史 {d.carried} 条 · 新增 {d.added.length} · 变更{" "}
        {d.changed.length} · 移出 {d.removed.length}
      </p>
      {d.scope_changed && (
        <div className="pp-warn">
          商机、联系人或分析配置已变更，历史评分需重算。
        </div>
      )}
      <p>沿用评分　{d.inherited.join("、") || "无"}</p>
      {d.scores
        .filter((x) => x.before !== x.after)
        .map((x) => (
          <div key={x.key}>
            {x.key}　{x.before ?? "空"} → {x.after ?? "空"}
          </div>
        ))}
      <p>
        GAP　延续 {d.retained.length} · 新增 {d.new_gaps.length} · 历史已关闭{" "}
        {d.closed.length}
      </p>
      {d.reviews.map((r) => (
        <div key={r.id}>
          <strong>
            {r.title} · 复检 {r.checked} 条
            {r.plan_revision ? " · 计划 V" + r.plan_revision : ""}
          </strong>
          {r.warning && <p className="pp-warn">{r.warning}</p>}
          {["task_review", "gap_review"].map(
            (k) =>
              r[k] && (
                <details key={k} open>
                  <summary>
                    {k === "task_review" ? "任务交付" : "GAP 消除"} ·{" "}
                    {labels[r[k].outcome] || r[k].outcome}
                  </summary>
                  <p>{r[k].summary}</p>
                  {r[k].missing.map((m, i) => (
                    <div className="pp-warn" key={i}>
                      {m}
                    </div>
                  ))}
                </details>
              ),
          )}
        </div>
      ))}
    </section>
  );
}
