import test from "node:test";
import assert from "node:assert/strict";
import {
  widget,
  temporalParts,
  temporalValue,
  numberLimits,
} from "./schemaFields.js";

test("Pydantic 格式、字段提示与旧中断快照", () => {
  for (const format of ["date", "time", "date-time", "uuid", "email", "uri"])
    assert.equal(widget({ type: "string", format, maxLength: 600 }), format);
  assert.equal(
    widget({
      description: "带时区的 ISO 时间，例如 2026-10-08T09:00:00+08:00",
    }),
    "date-time",
  );
  assert.equal(widget({ title: "验收日期要求", type: "string" }), "text");
  assert.equal(widget({ maxLength: 999, "x-widget": "text" }), "text");
});
test("编辑已有时间保留原始偏移及秒", () => {
  const original = "2026-12-17T12:30:45+05:30";
  const { wall, zone } = temporalParts("date-time", original);
  assert.equal(wall, "2026-12-17T12:30:45");
  assert.equal(temporalValue("date-time", wall, zone), original);
  assert.deepEqual(temporalParts("date-time", "2026-12-17T01:02:03.123456Z"), {
    wall: "2026-12-17T01:02:03.123",
    zone: "Z",
  });
  assert.equal(
    temporalValue("date-time", "2026-12-17T12:30", "Z"),
    "2026-12-17T12:30:00Z",
  );
});
test("本地时间按选中日期计算夏令时偏移，拒绝不存在的时间", () => {
  const prev = process.env.TZ;
  try {
    process.env.TZ = "America/New_York";
    assert.equal(
      temporalValue("date-time", "2026-07-17T10:20", ""),
      "2026-07-17T10:20:00-04:00",
    );
    assert.equal(
      temporalValue("date-time", "2026-12-17T10:20", ""),
      "2026-12-17T10:20:00-05:00",
    );
    assert.throws(() => temporalValue("date-time", "2026-03-08T02:30", ""));
  } finally {
    if (prev === undefined) delete process.env.TZ;
    else process.env.TZ = prev;
  }
});
test("纯日期、时间和无时区字段不附加偏移", () => {
  assert.equal(temporalValue("date", "2026-12-17", ""), "2026-12-17");
  assert.equal(temporalValue("time", "09:30", ""), "09:30:00");
  assert.equal(
    temporalValue("date-time", "2026-12-17T09:30", "", true),
    "2026-12-17T09:30:00",
  );
  assert.equal(temporalValue("date-time", "", "+08:00"), "");
});
test("整数上下限和小数步长", () => {
  assert.deepEqual(
    numberLimits({
      type: "integer",
      exclusiveMinimum: 0,
      exclusiveMaximum: 10,
    }),
    { min: 1, max: 9, step: 1 },
  );
  assert.equal(numberLimits({ type: "number", multipleOf: 0.01 }).step, 0.01);
});
