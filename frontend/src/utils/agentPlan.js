// 「下一步做什么」的**消费侧**取词与事实组装。
//
// 判据一份在 `core/agent_plan.build_plan`（后端只出缺口码与动作种类）；这里只做两件事：
//   1. `planSnapshot(...)` 把工作台手上**已有的事实**拼成请求体——不猜、不补默认值：
//      读不到的事实**不带那个键**（带了会让判据多出一档凭空结论，AGENTS #12）；
//   2. `gapLine(plan)` 按缺口码取一句人话。认不出的码**原样显示**：那是对端多了一个码，
//      藏起来就没人知道要补这一条（AGENTS #4）。
//
// 事实与判据分离的收益：同一次调试里「下一步做什么」只有一处判据，界面不再自己判断。

//: 缺口码 → 一句话。**必须与 `core/agent_plan.GAP_CODES` 逐码对齐**（契约测试钉住）。
//: 句子里带可执行的东西（加什么、点哪里），不解释机制。`{step}` 是**当前步骤名**
//: （搜索 / 详情 / 目录 / 正文），由调用侧（`gapLine` 的第二个参数）传进来——
//: 动作名不点对象的话，没人知道要跑的是哪一步。
const GAP_TEXT = {
  no_engine: "{step}还没跑过：点「从搜索开始调试」",
  rule_missing: "{step}规则还没生成：点「AI 补全」",
  page_not_recorded: "引擎没为{step}记录页面：先把它跑起来",
  no_url: "引擎没请求{step}的页面，也没有可用的上游链接：先检查上一步",
  page_fetch_missing: "页面没取回来：调试{step}再试",
  webview_unsupported: "这一段用到了本机没覆盖的页面能力：连 App 调试取证",
  request_condition: "{step}的请求条件对不上：自动修复会换一种请求方式，引擎通过才写回",
  no_wanted_nodes: "这一页没有这类节点：改选择器没用，先看{step}该不该换取数方式",
  runtime_missing: "内容在页面运行时里：先取运行时材料（本机渲染或连 App 调试）",
  no_hit: "规则在这份页面上一条都没选中：改选择器，或让 AI 提议一条",
  fail_content: "取到了但判定不达标：改规则后调试{step}",
  stale: "规则改过，旧结论不作数：调试{step}",
  unknown: "引擎暂时判不了{step}：看材料与事件流",
};

//: 拿不到步骤名时（非步骤上下文 / 单测）的兜底对象词
const STEP_FALLBACK = "该步";

//: 渲染声明（URL 规则末尾的请求选项）**不写进给用户看的那句话**：落源由程序做
//: （自动修复调引擎复核，通过后才把补丁交回草稿），让人照抄一段语法是最后手段。
//: 句子只说「自动修复会换一种请求方式」，不暴露 charset/webView 这类选项名。

/**
 * 按缺口码取一句话（没有缺口 → null）。
 *
 * 只回「是哪一档、该说什么」：界面一次只说一条（AGENTS #24），其余缺口由后端放在
 * `deferred_gaps` 里备查——**不在这里折叠展示**（现在没有折叠位，摆出来就是第二遍）。
 *
 * `stepLabel` = 当前步骤名（`utils/steps.STEP_LABELS` 的取值），填进句子里的 `{step}`。
 */
export function gapLine(plan, { stepLabel = "" } = {}) {
  const code = String(((plan || {}).gap || {}).code || "");
  if (!code) return null;
  const text = (GAP_TEXT[code] || code)
    .replaceAll("{step}", stepLabel || STEP_FALLBACK);
  return { code, text };
}

/**
 * 把工作台手上的事实拼成 `/agent-plan` 的请求体。
 *
 * **只带确证的事实**：`rendered` / `has_wanted` / `stats` 都只在真有值时出现。少了它们
 * 判据只是「少一档」，补一个默认值会变成「多一个凭空结论」——两者代价不同（AGENTS #12）。
 */
export function planSnapshot({ source = null, step = null, page = null,
                               layer = "", channel = "", webviewUnsupported = false } = {}) {
  const s = step && typeof step === "object" ? step : null;
  if (!s) return null;
  const name = String(s.name || "");
  const p = page && typeof page === "object" ? page : null;
  const layerVerdict = (p && p.page_layer) || null;
  const target = { step: name };
  if (name === "content") {
    // 「规则是不是空的」是全局前置：规则没写，换通道也读不出东西
    target.rule_empty = !String(((source || {}).ruleContent || {}).content || "").trim();
  }
  const pageFacts = { present: !!p };
  if (p) {
    if (typeof p.rendered === "boolean") pageFacts.rendered = p.rendered;
    if (p.render_reason) pageFacts.render_reason = String(p.render_reason);
    // 空层 + unsure = 拦截页：判据要用「为什么不是站点本身」，否则拦页面只能等引擎
    if (layerVerdict && layerVerdict.unsure) pageFacts.unsure = String(layerVerdict.unsure);
    if (layerVerdict && typeof layerVerdict.has_wanted === "boolean") {
      pageFacts.has_wanted = layerVerdict.has_wanted;
    }
    if (layerVerdict && layerVerdict.stats) pageFacts.stats = layerVerdict.stats;
  }
  const body = {
    layer: String(layer || ""),
    target,
    step: {
      verdict: String(s.verdict || ""),
      detail: String(s.detail || ""),
      page_id: String(s.page_id || ""),
      url: String(s.url || ""),
    },
    page: pageFacts,
    channel: String(channel || ""),
  };
  // 引擎的脚本异常常落在这一步的 values 里（不在 detail）：只转交有界的前几条，
  // 判据仍在后端——少了它，真正的解码失败会被判成「改选择器」。
  if (Array.isArray(s.values) && s.values.length) {
    body.step.values = s.values.slice(0, 20).map((v) => String(v ?? "").slice(0, 400));
  }
  if (webviewUnsupported) body.webview_unsupported = true;
  return body;
}
