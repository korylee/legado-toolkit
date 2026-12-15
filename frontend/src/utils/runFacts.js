// 运行事实：这次运行「手上是什么材料、在哪一层、渲染成没成、带没带登录态」，以及
// 只在真有异常时才出现的那几句告警。编辑页的档位组与调试视图共用这一份。
//
// 判据只有一份（AGENTS #10 同一条原则）：层 / 材料来源 / 渲染事实来自 `utils/debugMaterial`，
// WebView 能力边界来自 `utils/webviewCapability`——这里只做**排列与取舍**
// （哪几条给、什么顺序、悬停里放什么），不重算任何一条判据。
//
// 事实不是动作：token 只说观测到了什么，下一步做什么归编辑页运行条（`core/agent_plan`）。

import { layerRow, materialOrigin, renderLine } from "./debugMaterial.js";
import { webviewUnsupportedTitle, webviewUnsupportedView } from "./webviewCapability.js";

/**
 * 登录态（本机引擎那台才有这份事实：`cookie_len` / `cookie_note`）。
 * 非本机结果读不到 ⇒ 返回 null，不给这条——读不到 ≠ 没带（AGENTS #12）。
 */
function loginFact(run) {
  if (!run || String(run.source || "") !== "jvm") return null;
  const len = Number(run.cookie_len || 0);
  if (len > 0) return { text: "带登录态 " + len + " 字符", hint: "" };
  return {
    text: "没带登录态",
    hint: String(run.cookie_note || "") || "源域下没有可注入的 cookie：登录墙的源会取不到内容",
  };
}

/** 一条 WebView 能力边界的正文行（措辞照搬调试工作台里那一次渲染）。 */
function webviewLine(item) {
  const where = String(item.where || "");
  return (item.phase === "matched" ? "命中回填" : "调试主链") + "：" + item.text
    + (where ? "（" + where + "）" : "");
}

/**
 * 运行事实 → `{ tokens, alerts }`（`page` 是该步的页面对象，`run` 是结果体）。
 *
 * 两条都**用空数组表示没有**：token 没这条事实就不出；告警没有异常就一个都不摆
 * （「有异常才显示」是硬要求，空壳要能一眼看出没有）。
 */
export function runFacts({ run = null, page = null } = {}) {
  const tokens = [];
  const layer = layerRow(page);
  if (layer) {
    // 层证据行与 unsure 进悬停：正文只留「哪个层、这层叫什么」
    tokens.push({
      text: [layer.code, layer.label].filter(Boolean).join(" ") || layer.unsure,
      hint: [layer.lines.join("\n"), layer.unsure].filter(Boolean).join("\n"),
    });
  }
  const origin = materialOrigin(page);
  if (origin) tokens.push({ text: "来源：" + origin.label, hint: origin.hint || "" });
  const render = renderLine(page);
  if (render) tokens.push({ text: render.text, hint: render.hint || "" });
  const login = loginFact(run);
  if (login) tokens.push(login);

  const alerts = [];
  const notes = run && Array.isArray(run.static_notes) ? run.static_notes : [];
  for (const note of notes) {
    const text = String(note || "").trim();
    if (text) alerts.push({ text, hint: "" });
  }
  const webview = webviewUnsupportedView(run) || [];
  if (webview.length) {
    alerts.push({
      text: webviewUnsupportedTitle(webview),
      hint: webview.map(webviewLine).join("\n"),
    });
  }
  return { tokens, alerts };
}