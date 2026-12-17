import React, { useState } from "react";
import {
  localStamp,
  offsetAt,
  temporalParts,
  temporalValue,
  numberLimits,
  widget,
} from "./schemaFields";

// 折叠本地 Pydantic 引用。多种可能的数据结构由 JSON 编辑器兜底。
function resolve(root, s) {
  const optional = s.anyOf?.filter((x) => x.type !== "null");
  if (optional?.length === 1) s = { ...s, ...optional[0], anyOf: undefined };
  if (s.$ref?.startsWith("#/$defs/"))
    s = { ...root.$defs?.[s.$ref.slice(8)], ...s };
  return s;
}
function initial(root, s, depth = 0) {
  if (depth > 8) return undefined;
  if ("default" in s) return s.default;
  s = resolve(root, s);
  if ("const" in s) return s.const;
  if (s.enum) return s["x-explicit"] ? undefined : s.enum[0];
  if (s.type === "boolean") return false;
  if (s.type === "array")
    return Array.from({ length: Math.min(s.minItems || 0, 10) }, () =>
      initial(root, s.items || {}, depth + 1),
    );
  if (s.properties)
    return Object.fromEntries(
      Object.entries(s.properties)
        .filter(
          ([k, v]) =>
            (s.required ?? s.else?.required)?.includes(k) || "default" in v,
        )
        .map(([k, v]) => [k, initial(root, v, depth + 1)]),
    );
  return s.type === "string" ? "" : undefined;
}
function TemporalField({ kind, schema, props, value, change }) {
  const { wall, zone } = temporalParts(kind, value);
  const isStamp = kind === "date-time";
  const naive = schema["x-timezone"] === "naive";
  const [error, setError] = useState("");
  const picker = React.useRef(null);
  function update(input) {
    try {
      const next = temporalValue(kind, input.value, zone, naive);
      input.setCustomValidity("");
      setError("");
      change(
        !next && !props.required && !input.validity.badInput ? undefined : next,
      );
    } catch (e) {
      input.setCustomValidity(e.message);
      setError(e.message);
    }
  }
  const offset = zone === "Z" ? "+00:00" : zone;
  return (
    <div className="ag-temporal">
      <input
        {...props}
        ref={picker}
        type={isStamp ? "datetime-local" : kind}
        step={kind === "date" ? 1 : "any"}
        value={wall}
        onChange={(e) => update(e.currentTarget)}
      />
      <div className="ag-time-help">
        <small>
          {isStamp && !naive
            ? offset
              ? "UTC" + offset
              : "浏览器本地时区 · " +
                Intl.DateTimeFormat().resolvedOptions().timeZone
            : offset
              ? "UTC" + offset
              : ""}
        </small>
        <button
          type="button"
          onClick={() => {
            const d = new Date();
            const stamp = localStamp(d);
            picker.current.setCustomValidity("");
            setError("");
            if (kind === "date") change(stamp.slice(0, 10));
            else if (kind === "time")
              change(stamp.slice(11) + (zone ? offsetAt(d) : ""));
            else change(stamp + (naive ? "" : offsetAt(d)));
          }}
        >
          {kind === "date" ? "今天" : "当前时间"}
        </button>
      </div>
      {error && <small role="alert">{error}</small>}
    </div>
  );
}

function ObjectFields({ root, s, value, change, depth }) {
  const visible = (prop, data) =>
    Object.entries(prop["x-show-if"] || {}).every(([key, allowed]) =>
      allowed.includes(data?.[key]),
    );
  const update = (key, prop, next) => {
    const patch = prop["x-fill"]?.[next] || s["x-clear-on-edit"]?.[key];
    const merged = { ...value, ...patch, [key]: next };
    for (const [name, field] of Object.entries(s.properties)) {
      if (
        field["x-show-if"] &&
        visible(field, value) &&
        !visible(field, merged) &&
        !Object.hasOwn(field, "default")
      )
        delete merged[name];
    }
    change(merged);
  };
  const fields = [],
    more = [];
  for (const [k, v] of Object.entries(s.properties)) {
    if (!visible(v, value)) continue;
    const choices = v["x-options"];
    const options = choices?.values?.[value?.[choices.field]];
    const field = (
      <Field
        key={k}
        root={root}
        name={k}
        schema={options ? { ...v, enum: options } : v}
        value={value?.[k]}
        required={
          !!(s.required ?? s.else?.required)?.includes(k) ||
          !!v["x-required-visible"]
        }
        depth={depth + 1}
        change={(x) => update(k, v, x)}
      />
    );
    (v["x-advanced"] ? more : fields).push(field);
  }
  return (
    <>
      {s["x-presets"]?.length > 0 && (
        <label>
          {s["x-preset-title"] || "快速填入"}
          <select
            value=""
            onChange={(e) => {
              if (e.target.value)
                change({
                  ...value,
                  ...s["x-presets"][Number(e.target.value)].values,
                });
            }}
          >
            <option value="">选择后填入对应字段，也可手填</option>
            {s["x-presets"].map((preset, i) => (
              <option key={i} value={i}>
                {preset.label}
              </option>
            ))}
          </select>
        </label>
      )}
      {fields}
      {more.length > 0 && (
        <details className="ag-more">
          <summary>更多字段（{more.length}）</summary>
          {more}
        </details>
      )}
    </>
  );
}

function Field({
  root,
  schema,
  value,
  change,
  name,
  depth = 0,
  required = true,
}) {
  const s = resolve(root, schema),
    title = name.startsWith("第 ") ? name : s.title || name;
  const label = (
    <span>
      {title}
      {required && <em> *</em>}
    </span>
  );
  const props = { required, "aria-label": title };
  const kind = widget(s);
  const placeholder = s["x-placeholder"] ?? s.examples?.[0] ?? "";
  if (kind === "hidden") return null;
  if (
    depth > 8 ||
    s.oneOf ||
    s.anyOf ||
    (!s.enum &&
      !s.properties &&
      !["array", "boolean", "integer", "number", "string"].includes(s.type))
  )
    return <JsonField value={value} label={title} change={change} />;
  if (!required && (value === null || value === undefined))
    return (
      <button
        type="button"
        onClick={() =>
          change(
            initial(
              root,
              Object.fromEntries(
                Object.entries(s).filter(([k]) => k !== "default"),
              ),
            ) ??
              (s.properties
                ? {}
                : s.type === "array"
                  ? []
                  : s.type === "boolean"
                    ? false
                    : (s.enum?.[0] ?? "")),
          )
        }
      >
        ＋ 设置{title}
      </button>
    );
  let content;
  if ("const" in s)
    content = <input {...props} readOnly value={String(s.const)} />;
  else if (s.enum)
    content = (
      <select
        {...props}
        value={s.enum.includes(value) ? s.enum.indexOf(value) : ""}
        onChange={(e) => change(s.enum[Number(e.target.value)])}
      >
        <option value="" disabled>
          请选择
        </option>
        {s.enum.map((v, i) => (
          <option key={i} value={i}>
            {s["x-enum-labels"]?.[v] ?? String(v)}
          </option>
        ))}
      </select>
    );
  else if (s.properties)
    content = <ObjectFields {...{ root, s, value, change, depth }} />;
  else if (s.type === "array") {
    const rows = Array.isArray(value) ? value : [];
    content = (
      <>
        {rows.map((item, i) => {
          const keep = s["x-preserve"];
          const locked =
            keep &&
            item?.[keep.key] &&
            s.default?.some((row) => row[keep.key] === item[keep.key]);
          const replace = locked && rows.length <= (s.minItems || 0);
          return (
            <div className="ag-item" key={locked ? item[keep.key] : i}>
              <button
                type="button"
                disabled={!locked && rows.length <= (s.minItems || 0)}
                onClick={() =>
                  change(
                    replace
                      ? rows.map((v, j) =>
                          i === j ? initial(root, s.items) : v,
                        )
                      : rows.filter((_, j) => j !== i),
                  )
                }
              >
                {replace ? "移除并重新填写" : "移除第 " + (i + 1) + " 项"}
              </button>
              {locked ? (
                <div className="ag-preserved">
                  <b>已提交 · 第 {i + 1} 项</b>
                  {keep.fields.map((k) => (
                    <p key={k}>{item[k]}</p>
                  ))}
                </div>
              ) : (
                <Field
                  root={root}
                  schema={s.items || {}}
                  value={item}
                  name={"第 " + (i + 1) + " 项"}
                  depth={depth + 1}
                  change={(x) => change(rows.map((v, j) => (j === i ? x : v)))}
                />
              )}
            </div>
          );
        })}
        <button
          type="button"
          disabled={rows.length >= s.maxItems}
          onClick={() => change([...rows, initial(root, s.items || {})])}
        >
          ＋ 添加{title}
        </button>
      </>
    );
  } else if (s.type === "boolean")
    content = (
      <select
        aria-label={title}
        value={String(!!value)}
        onChange={(e) => change(e.target.value === "true")}
      >
        <option value="true">是</option>
        <option value="false">否</option>
      </select>
    );
  else if (["date", "date-time", "time"].includes(kind))
    content = <TemporalField {...{ kind, schema: s, props, value, change }} />;
  else if (s.type === "number" || s.type === "integer")
    content = (
      <input
        {...props}
        type="number"
        {...numberLimits(s)}
        placeholder={placeholder}
        value={value ?? ""}
        onChange={(e) =>
          change(e.target.value === "" ? undefined : e.target.valueAsNumber)
        }
      />
    );
  else if (
    kind === "textarea" ||
    (!s["x-widget"] && !s.format && (name === "note" || name === "quote"))
  )
    content = (
      <textarea
        {...props}
        rows={s["x-rows"] ?? 3}
        minLength={s.minLength}
        placeholder={placeholder}
        value={value ?? ""}
        maxLength={s.maxLength}
        onChange={(e) => change(e.target.value)}
      />
    );
  else
    content = (
      <input
        {...props}
        type={
          {
            uri: "url",
            url: "url",
            email: "email",
            password: "password",
            tel: "tel",
          }[kind] || "text"
        }
        placeholder={
          placeholder ||
          (kind === "uuid" ? "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" : "")
        }
        pattern={
          kind === "uuid"
            ? "[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}"
            : undefined
        }
        minLength={s.minLength}
        maxLength={s.maxLength}
        value={value ?? ""}
        onChange={(e) => change(e.target.value)}
      />
    );
  return (
    <div className="ag-field">
      {(depth > 0 || !s.properties) && label}
      {s.description && <small>{s.description}</small>}
      {content}
      {kind === "textarea" && s.maxLength && (
        <small className="ag-count">
          {String(value ?? "").length} / {s.maxLength}
        </small>
      )}
      {!required && s.default == null && (
        <button type="button" onClick={() => change(undefined)}>
          取消设置
        </button>
      )}
    </div>
  );
}
function JsonField({ value, label, change }) {
  const [text, set] = useState(JSON.stringify(value ?? null, null, 2));
  return (
    <label>
      {label} · JSON
      <textarea
        rows={5}
        required
        value={text}
        onChange={(e) => {
          set(e.target.value);
          try {
            change(JSON.parse(e.target.value));
            e.target.setCustomValidity("");
          } catch {
            e.target.setCustomValidity("请输入有效 JSON");
          }
        }}
      />
    </label>
  );
}
export function seed(schema, sample) {
  return sample ?? initial(schema, schema);
}
export default function SchemaForm({ schema, value, onChange }) {
  const [raw, toggle] = useState(false),
    [text, set] = useState(""),
    [error, report] = useState("");
  return (
    <div className="ag-form">
      <button
        type="button"
        onClick={() => {
          if (raw) {
            try {
              onChange(JSON.parse(text));
              report("");
            } catch {
              report("请输入有效 JSON");
              return;
            }
          } else set(JSON.stringify(value ?? null, null, 2));
          toggle(!raw);
        }}
      >
        {raw ? "表单模式" : "编辑 JSON"}
      </button>
      {raw ? (
        <textarea
          rows={12}
          value={text}
          required
          onChange={(e) => {
            set(e.target.value);
            try {
              onChange(JSON.parse(e.target.value));
              e.target.setCustomValidity("");
              report("");
            } catch {
              e.target.setCustomValidity("请输入有效 JSON");
              report("JSON 格式有误");
            }
          }}
        />
      ) : (
        <Field
          root={schema}
          schema={schema}
          value={value}
          change={onChange}
          name="输入值"
        />
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
