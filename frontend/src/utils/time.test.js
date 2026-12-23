import test from "node:test";
import assert from "node:assert/strict";
import { clockText, pad2, stampOf } from "./time.js";

test("补零：个位数补到两位，多位数原样", () => {
  assert.equal(pad2(5), "05");
  assert.equal(pad2(12), "12");
  assert.equal(pad2(0), "00");
});

test("时钟串：没时间给占位，有时间按本地时分秒", () => {
  assert.equal(clockText(0), "--:--:--");
  assert.equal(clockText(null), "--:--:--");
  const d = new Date(2026, 9, 5, 9, 8, 7);
  assert.equal(clockText(d.getTime() / 1000), "09:08:07");
});

test("时间戳：本地 YYYY-MM-DD HH:MM:SS", () => {
  assert.equal(stampOf(new Date(2026, 0, 2, 3, 4, 5)), "2026-01-02 03:04:05");
});
