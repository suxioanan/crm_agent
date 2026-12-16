import React, { useState } from "react";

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
  if (s.enum) return s.enum[0];
  if (s.type === "boolean") return false;
  if (s.type === "array")
    return Array.from({ length: Math.min(s.minItems || 0, 10) }, () =>
      initial(root, s.items || {}, depth + 1),
    );
  if (s.properties)
    return Object.fromEntries(
      Object.entries(s.properties)
        .filter(([k, v]) => s.required?.includes(k) || "default" in v)
        .map(([k, v]) => [k, initial(root, v, depth + 1)]),
    );
  return s.type === "string" ? "" : undefined;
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
  if (s.enum)
    content = (
      <select
        {...props}
        value={s.enum.indexOf(value)}
        onChange={(e) => change(s.enum[Number(e.target.value)])}
      >
        <option value="-1" disabled>
          请选择
        </option>
        {s.enum.map((v, i) => (
          <option key={i} value={i}>
            {String(v)}
          </option>
        ))}
      </select>
    );
  else if (s.properties)
    content = Object.entries(s.properties)
      .filter(
        ([k]) =>
          !["can_correct", "active"].includes(k) ||
          !s.properties.statement_kind,
      )
      .map(([k, v]) => (
        <Field
          key={k}
          root={root}
          name={k}
          schema={v}
          value={value?.[k]}
          required={!!s.required?.includes(k)}
          depth={depth + 1}
          change={(x) => change({ ...value, [k]: x })}
        />
      ));
  else if (s.type === "array") {
    const rows = Array.isArray(value) ? value : [];
    content = (
      <>
        {rows.map((item, i) => (
          <div className="ag-item" key={i}>
            <button
              type="button"
              disabled={rows.length <= (s.minItems || 0)}
              onClick={() => change(rows.filter((_, j) => j !== i))}
            >
              移除第 {i + 1} 项
            </button>
            <Field
              root={root}
              schema={s.items || {}}
              value={item}
              name={"第 " + (i + 1) + " 项"}
              depth={depth + 1}
              change={(x) => change(rows.map((v, j) => (j === i ? x : v)))}
            />
          </div>
        ))}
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
  else if (s.type === "number" || s.type === "integer")
    content = (
      <input
        {...props}
        type="number"
        step={s.type === "integer" ? 1 : "any"}
        min={s.minimum}
        max={s.maximum}
        value={value ?? ""}
        onChange={(e) =>
          change(e.target.value === "" ? undefined : e.target.valueAsNumber)
        }
      />
    );
  else if (s.maxLength >= 500 || name === "note" || name === "quote")
    content = (
      <textarea
        {...props}
        rows={3}
        value={value ?? ""}
        maxLength={s.maxLength}
        onChange={(e) => change(e.target.value)}
      />
    );
  else
    content = (
      <input
        {...props}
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
      {!required && (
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
