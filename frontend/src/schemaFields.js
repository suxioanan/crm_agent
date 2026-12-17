// Pydantic 的 format 优先。旧版中断快照只有字符串和 ISO 时间说明。
export function widget(schema) {
  const hint = schema["x-widget"];
  if (hint) return hint;
  if (schema.format) return schema.format;
  if (/带时区的 ISO 时间/.test(schema.description || "")) return "date-time";
  return schema.maxLength >= 500 ? "textarea" : "text";
}

const pad = (n) => String(n).padStart(2, "0");
export function localStamp(d) {
  return (
    [d.getFullYear(), pad(d.getMonth() + 1), pad(d.getDate())].join("-") +
    "T" +
    [d.getHours(), d.getMinutes(), d.getSeconds()].map(pad).join(":")
  );
}

export function offsetAt(date) {
  const minutes = -date.getTimezoneOffset();
  return (
    (minutes < 0 ? "-" : "+") +
    pad(Math.floor(Math.abs(minutes) / 60)) +
    ":" +
    pad(Math.abs(minutes) % 60)
  );
}

// 显示原记录的墙上时间，避免把 +08:00 当成 UTC。仅编辑时才重写秒和偏移。
export function temporalParts(kind, value) {
  const raw = String(value ?? "");
  const zone =
    kind === "date" ? "" : raw.match(/(Z|[+-]\d{2}:\d{2})$/i)?.[0] || "";
  const wall = raw
    .slice(0, raw.length - zone.length)
    .replace(" ", "T")
    .replace(/(\.\d{3})\d+$/, "$1");
  return { wall, zone };
}

export function temporalValue(kind, wall, zone, naive = false) {
  if (!wall || kind === "date") return wall;
  const seconds = /(?:^|T)\d\d:\d\d$/.test(wall) ? wall + ":00" : wall;
  if (kind === "time" || zone) return seconds + zone;
  if (naive) return seconds;
  const local = new Date(seconds);
  if (isNaN(local.getTime()) || localStamp(local) !== seconds.slice(0, 19))
    throw new Error("本地时区不存在该时间，请重新选择。");
  return seconds + offsetAt(local);
}

export function numberLimits(s) {
  const integer = s.type === "integer";
  const min =
    s.exclusiveMinimum != null && integer
      ? Math.floor(s.exclusiveMinimum) + 1
      : s.minimum;
  const max =
    s.exclusiveMaximum != null && integer
      ? Math.ceil(s.exclusiveMaximum) - 1
      : s.maximum;
  const step =
    s.multipleOf && (!min || Number.isInteger(min / s.multipleOf))
      ? s.multipleOf
      : integer
        ? 1
        : "any";
  return { min, max, step };
}
