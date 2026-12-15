// 运行事实的断言：一行 token 给哪几条、告警什么时候才有内容。
// 只钉**可观察的行为**（没有事实就不出、没有异常就空、顺序与运行来源门），不重测
// `debugMaterial` / `webviewCapability` 已经钉过的判据本身。
import assert from "node:assert/strict";
import test from "node:test";

import { runFacts } from "./runFacts.js";

test("没有运行/没有页面 → 两条都是空数组，不造事实也不摆告警壳", () => {
  assert.deepEqual(runFacts(), { tokens: [], alerts: [] });
  assert.deepEqual(runFacts({ run: null, page: null }), { tokens: [], alerts: [] });
  // 页面在、但这一页没有任何事实：层/来源/渲染都不出（读不到 ≠ 有）
  assert.deepEqual(runFacts({ page: { url: "https://a.test" } }).tokens, []);
});

test("token 按 层 → 材料 → 渲染 → 登录态 排；登录态只有本机引擎那台给", () => {
  const page = {
    origin: "fetch",
    fetched_at: "2026-10-21 09:12",
    cached: false,
    rendered: false,
    render_reason: "no_url",
    page_layer: { layer: "L2", evidence: [{ why: "内容由 JS 写入", source: "index.html", line: 12 }] },
  };
  const facts = runFacts({ run: { source: "jvm", cookie_len: 128 }, page });

  assert.deepEqual(facts.tokens.map((t) => t.text), [
    "L2 容器在、内容要渲染",
    "来源：另抓的一份（2026-10-21 09:12）",
    "这一页要渲染但没成：既没有 url 也没有 html",
    "带登录态 128 字符",
  ]);
  // 细节进悬停：层证据行（含出处）与来源注脚，正文里不重复
  assert.match(facts.tokens[0].hint, /内容由 JS 写入 · index\.html 第 12 行/);
  assert.match(facts.tokens[1].hint, /可能与引擎看到的不同/);
  assert.equal(facts.tokens[2].hint, "");

  // 非本机结果读不到这份事实 ⇒ 不给这条，不能显示成「没带登录态」
  assert.equal(runFacts({ run: { source: "other", cookie_len: 128 }, page }).tokens.length, 3);
  // 本机引擎没带：说清后果（hint 兜底文案由后端 `cookie_note` 或这句承担）
  const bare = runFacts({ run: { source: "jvm" }, page });
  assert.equal(bare.tokens[3].text, "没带登录态");
  assert.match(bare.tokens[3].hint, /登录墙的源会取不到内容/);
});

test("告警只有真异常才出现：静态错配逐条出，WebView 边界才聚成一条", () => {
  // 没有异常 → 一个空壳都不许摆
  assert.deepEqual(runFacts({ run: { source: "jvm", static_notes: [] } }).alerts, []);

  const notes = runFacts({
    run: { source: "jvm", static_notes: ["webJs 配了但 URL 规则没开 webView", ""] },
  });
  assert.equal(notes.alerts.length, 1, "空串不算一条错配");
  assert.equal(notes.alerts[0].text, "webJs 配了但 URL 规则没开 webView");

  const webview = runFacts({
    run: {
      source: "jvm",
      webview_unsupported: [
        { code: "unsupported_is_rule", url: "https://a.test", phase: "debug" },
        { code: "unsupported_is_rule_local", url: "", phase: "matched" },
      ],
    },
  });
  assert.equal(webview.alerts.length, 1);
  assert.equal(webview.alerts[0].text, "调试主链有未覆盖的 WebView 能力");
  // 逐字文案归 `webviewCapability` 测；这里只钉 runFacts 的「聚成一条 + 每阶段一行」
  assert.equal(webview.alerts[0].hint.split("\n").length, 2);
  assert.match(webview.alerts[0].hint, /https:\/\/a\.test/);
  // 非本机结果不经侧车：那份边界不属于它，不能借用成告警
  assert.deepEqual(runFacts({
    run: { source: "other", webview_unsupported: [{ code: "unsupported_is_rule", phase: "debug" }] },
  }).alerts, []);
});