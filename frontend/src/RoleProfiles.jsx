import React, { useState, useRef } from "react";
const labels = {
  confirmed: "已核实",
  pending: "待核实",
  rejected: "已驳回",
  revoked: "已撤销",
  supporter: "支持者",
  power_supporter: "权力支持者",
  confirm: "核实角色",
  change: "变更或续期",
  revoke: "撤销角色",
  reject: "驳回建议",
};
const status = (p) => (p.expired ? "已到期" : labels[p.status]);
const date = (x) => (x ? new Date(x).toLocaleString("zh-CN") : "长期");
export default function RoleProfiles({ api, openRun }) {
  const dialog = useRef(null),
    seq = useRef(0);
  const [rows, setRows] = useState([]),
    [hist, H] = useState([]),
    [q, Q] = useState(""),
    [error, E] = useState(""),
    [busy, B] = useState(false),
    [editing, S] = useState(false),
    [action, A] = useState("");
  const item = hist[0];
  async function reload() {
    E("");
    const token = ++seq.current;
    try {
      const r = await api("pp-roles");
      if (token === seq.current) {
        setRows(r);
        H([]);
        S(false);
      }
    } catch (e) {
      E(e.message);
    }
  }
  async function select(p) {
    E("");
    const token = ++seq.current;
    try {
      const h = await api("pp-roles/" + p.profile_id);
      if (token !== seq.current) return;
      H(h);
      A(h[0].status === "confirmed" ? "change" : "confirm");
      S(true);
    } catch (e) {
      E(e.message);
    }
  }
  async function save(e) {
    e.preventDefault();
    E("");
    const f = Object.fromEntries(new FormData(e.currentTarget));
    for (const key of ["valid_from", "valid_to"])
      if (f[key]) f[key] = new Date(f[key]).toISOString();
      else delete f[key];
    if (!f.identity_key) delete f.identity_key;
    B(true);
    try {
      const saved = await api(
        item ? "pp-roles/" + item.profile_id : "pp-roles",
        { ...f, action, expected_revision: item?.revision || 0 },
      );
      await reload();
      await select(saved);
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  const options =
    item?.status === "confirmed"
      ? ["change", "revoke"]
      : item?.status === "pending"
        ? ["confirm", "reject"]
        : ["confirm"];
  return (
    <>
      <button
        type="button"
        onClick={() => {
          dialog.current.showModal();
          reload();
        }}
      >
        角色档案
      </button>
      <dialog ref={dialog} className="profile-dialog">
        <header>
          <strong>联系人角色档案</strong>
          <button onClick={() => dialog.current.close()}>关闭</button>
        </header>
        <p>
          同商机按有效期复用。同客户的其他商机只提供核实线索。更改后请新建调试，旧快照不会改写。
        </p>
        {error && <div className="pp-warn">{error}</div>}
        <div className="profile-grid">
          <section>
            <header>
              <input
                aria-label="搜索档案"
                placeholder="客户、商机或联系人 UUID"
                value={q}
                onChange={(e) => Q(e.target.value)}
              />
              <button disabled={busy} onClick={reload}>
                刷新
              </button>
              <button
                disabled={busy}
                onClick={() => {
                  seq.current++;
                  H([]);
                  A("confirm");
                  S(true);
                  E("");
                }}
              >
                新建
              </button>
            </header>
            {!rows.length && (
              <p>暂无角色档案。新建或在有商机 UUID 的调试中复核角色。</p>
            )}
            {rows
              .filter((p) =>
                [p.customer, p.title, p.contact_id, p.opportunity_id, status(p)]
                  .join(" ")
                  .toLowerCase()
                  .includes(q.trim().toLowerCase()),
              )
              .map((p) => (
                <button
                  className="profile-row"
                  disabled={busy}
                  aria-pressed={item?.profile_id === p.profile_id}
                  key={p.profile_id}
                  onClick={() => select(p)}
                >
                  <strong>
                    {p.title} · {status(p)}
                  </strong>
                  <span>
                    {p.customer} · {labels[p.role] || "仅职能"} · V{p.revision}
                  </span>
                  <small>
                    {p.contact_id || "待核实联系人"} ·{" "}
                    {p.profile_id.slice(0, 8)}
                  </small>
                </button>
              ))}
          </section>
          <section>
            {!editing ? (
              <p>选择档案查看证据来源、有效期与版本记录。</p>
            ) : (
              <>
                {item && (
                  <>
                    <strong>
                      {item.customer} · {item.title}
                    </strong>
                    <p>
                      商机 {item.opportunity_id}
                      <br />
                      客户 {item.customer_id || "未提供 UUID，限本商机"}
                    </p>
                    <p>
                      {item.functions.join("、")} · {item.evidence.length}{" "}
                      条依据
                    </p>
                    {item.source_job && (
                      <button
                        disabled={busy}
                        onClick={() => {
                          dialog.current.close();
                          openRun(item.source_job);
                        }}
                      >
                        查看来源调试
                      </button>
                    )}
                  </>
                )}
                <form
                  className="profile-form"
                  key={(item?.profile_id || "new") + item?.revision}
                  onSubmit={save}
                >
                  {!item &&
                    [
                      ["customer", "客户名称"],
                      ["customer_id", "客户 UUID"],
                      ["title", "商机名称"],
                      ["opportunity_id", "商机 UUID"],
                      ["identity_key", "渠道账号映射键（选填）"],
                    ].map(([k, t]) => (
                      <label key={k}>
                        {t}
                        <input required={k !== "identity_key"} name={k} />
                      </label>
                    ))}
                  <label>
                    档案操作
                    <select value={action} onChange={(e) => A(e.target.value)}>
                      {options.map((k) => (
                        <option key={k} value={k}>
                          {labels[k]}
                        </option>
                      ))}
                    </select>
                  </label>
                  {["confirm", "change"].includes(action) && (
                    <>
                      <label>
                        联系人 UUID
                        <input
                          name="contact_id"
                          defaultValue={item?.contact_id || ""}
                          readOnly={!!item?.contact_id}
                          required
                        />
                      </label>
                      <label>
                        已核实角色
                        <select
                          name="role"
                          defaultValue={item?.role || ""}
                          required
                        >
                          <option value="">选择已核实角色</option>
                          <option value="supporter">支持者</option>
                          <option value="power_supporter">权力支持者</option>
                        </select>
                      </label>
                      <label>
                        生效时间（留空从现在开始）
                        <input name="valid_from" type="datetime-local" />
                      </label>
                      <label>
                        到期时间（留空长期有效）
                        <input name="valid_to" type="datetime-local" />
                      </label>
                    </>
                  )}
                  <label>
                    本次核实依据或变更原因
                    <textarea
                      name="reason"
                      required
                      minLength={2}
                      maxLength={300}
                    />
                  </label>
                  <button className="pp-go" disabled={busy}>
                    保存 · {labels[action]}
                  </button>
                </form>
                {hist.map((r) => (
                  <article key={r.revision}>
                    <b>
                      V{r.revision} · {labels[r.status]} ·{" "}
                      {labels[r.role] || "仅职能"}
                    </b>
                    <p>{r.reason}</p>
                    <small>
                      记录于 {date(r.created)}
                      {r.status === "confirmed" && (
                        <>
                          <br />
                          有效期 {date(r.valid_from)} 至 {date(r.valid_to)}
                        </>
                      )}
                    </small>
                  </article>
                ))}
              </>
            )}
          </section>
        </div>
      </dialog>
    </>
  );
}
