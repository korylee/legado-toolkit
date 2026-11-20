import assert from "node:assert/strict";
import test from "node:test";
import { dotClass, stripItems } from "./stepStrip.js";

test("条目：中文标签、悬停原因、按 stepResult 兜底判结论", () => {
  const items = stripItems({
    steps: [
      { name: "search", verdict: "pass", has_notes: false, values_count: 12,
        structured: { total: 12, kind: "books" } },
      { name: "toc", verdict: "fail", reason: "章节列表为空" },
      { name: "explore" },   // 没有 verdict：不给芯片，也不该丢掉这一步
    ],
  });
  assert.deepEqual(items.map((i) => i.name), ["search", "toc", "explore"]);
  assert.equal(items[0].label, "搜索");
  assert.deepEqual(items[0].verdict, { label: "通过", type: "success" });
  assert.equal(items[1].title, "章节列表为空");
  assert.deepEqual(items[1].verdict, { label: "失败", type: "danger" });
  // pass + 附注 = 黄（点与芯片同色）；纯 pass 才是绿
  const noted = stripItems({ steps: [{ name: "search", verdict: "pass", has_notes: true }] });
  assert.deepEqual(noted[0].verdict, { label: "通过", type: "warning" });
  assert.equal(items[2].label, "发现");
  assert.equal(items[2].verdict, null, "没给结论就不挂芯片（stepResult 的 unknown 是显示默认值）");
  assert.equal(items[2].dot, "", "没给结论也不给颜色");
  // 认不出的步名原样显示，不猜一个中文名
  assert.equal(stripItems({ steps: [{ name: "custom" }] })[0].label, "custom");
});

test("圆点：fail 红 / unknown 灰 / pass 带附注黄 / 纯 pass 绿", () => {
  assert.equal(dotClass({ verdict: "fail" }), "err");
  assert.equal(dotClass({ verdict: "unknown" }), "unknown");
  assert.equal(dotClass({ verdict: "pass", has_notes: true }), "warn");
  assert.equal(dotClass({ verdict: "pass", has_notes: false }), "ok");
  assert.equal(dotClass({ verdict: "pass" }), "ok");
  assert.equal(dotClass({}), "", "没有结论的步骤不给绿点（绿点会被读成「这一步没问题」）");
  assert.equal(dotClass(null), "");
});

test("差异芯片：同一状态不挂，改动了才挂", () => {
  const items = stripItems({
    steps: [{ name: "search" }, { name: "content" }],
    diffByName: { search: { name: "search", status: "same" },
                  content: { name: "content", status: "regressed" } },
  });
  assert.equal(items[0].diff, null, "same 不挂芯片（否则步骤条变彩条）");
  assert.equal(items[1].diff.type, "danger");
});