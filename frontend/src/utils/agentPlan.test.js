// 「下一步做什么」消费侧取词：按缺口码取一句人话。

import assert from "node:assert/strict";
import test from "node:test";
import { gapLine, primaryView } from "./agentPlan.js";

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

test("primaryView 只读后端 primary_action 决定按钮与阻塞文案", () => {
  const ai = primaryView({ primary_action: { kind: "ai_assist", uses_model: true,
    reason_code: "fail_content" } }, { stepLabel: "正文" });
  assert.equal(ai.label, "AI 补全");
  assert.equal(ai.kind, "ai_assist");
  assert.match(ai.title, /补全正文规则/);
  assert.equal("replaceExisting" in ai, false);
  const fix = primaryView({ primary_action: { kind: "auto_fix",
    reason_code: "request_condition" } }, { stepLabel: "目录" });
  assert.equal(fix.label, "自动修复");
  const blocked = primaryView({ primary_action: { kind: "human",
    blocked_reason_code: "login_wall", reason_code: "request_condition" } });
  assert.equal(blocked.label, "");
  assert.match(blocked.blockedReason, /登录或验证/);
  const render = primaryView({ primary_action: { kind: "debug", render: true } },
    { stepLabel: "正文" });
  assert.equal(render.label, "渲染并调试正文");
  const script = primaryView({
    primary_action: { kind: "edit", target: "script", uses_model: false,
                      reason_code: "script_error" },
  }, { stepLabel: "搜索" });
  assert.equal(script.label, "修改搜索脚本");
  assert.match(script.title, /手动修改/);
  assert.equal(script.target, "script");
  assert.equal(script.usesModel, false);
  const line = gapLine({ gap: { code: "script_error", detail: "ReferenceError: x" } },
                       { stepLabel: "搜索" });
  assert.match(line.text, /手动修改/);
  assert.equal(line.detail, "ReferenceError: x");
  assert.equal(primaryView({}), null);
});
