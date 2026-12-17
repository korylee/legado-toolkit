// 「下一步做什么」消费侧取词：按缺口码取一句人话。

import assert from "node:assert/strict";
import test from "node:test";
import { FIX_ACTIONS, fixView, gapLine } from "./agentPlan.js";

test("gapLine speaks one sentence per gap code, unknown codes show raw", () => {
  // 请求条件这一档指向**能替人做的动作**（自动修复会落成源改动并复核）；选项语法
  // （`,{"webView":true}` / charset）不进给用户看的那句话——落源是程序的事
  const line = gapLine({ gap: { code: "request_condition" } });
  assert.equal(line.code, "request_condition");
  assert.match(line.text, /自动修复/);
  assert.doesNotMatch(line.text, /webView|charset/);
  // 句子里的对象是**当前步骤名**（调用侧注入）：不写「这一步」这类代词
  assert.match(gapLine({ gap: { code: "stale" } }, { stepLabel: "正文" }).text, /调试正文/);
  assert.match(gapLine({ gap: { code: "stale" } }).text, /该步/);
  // 没有缺口 → 不说话
  assert.equal(gapLine({ gap: null }), null);
  assert.equal(gapLine({}), null);
  // 认不出的码原样显示：藏起来就没人知道对端多了一个码
  assert.equal(gapLine({ gap: { code: "x_new" } }).text, "x_new");
});

test("fixView 按 fix.kind 给动作与对象文案，未知 kind 原样显示", () => {
  for (const kind of Object.keys(FIX_ACTIONS)) {
    assert.ok(fixView({ fix: { kind } }, { stepLabel: "正文" }).action, kind);
  }
  const regen = fixView({ fix: { kind: "regenerate_stage" } }, { stepLabel: "正文" });
  assert.equal(regen.action, "regenerate_stage");
  assert.equal(regen.label, "AI 补全正文");
  assert.equal(fixView({ fix: { kind: "regenerate_stage" } }).label, "AI 补全");
  assert.equal(fixView({ fix: { kind: "edit_rule" } }, { stepLabel: "目录" }).label,
               "AI 补全目录");
  assert.equal(fixView({ fix: { kind: "x_new" } }, { stepLabel: "目录" }).label, "x_new");
  assert.equal(fixView({ fix: null }), null);
});
