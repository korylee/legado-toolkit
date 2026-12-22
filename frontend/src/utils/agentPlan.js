// 「下一步做什么」的**消费侧**取词。
//
// 判据一份在 `core/agent_plan.build_plan`（后端只出缺口码与动作种类），事实由后端
// `backend/jobs/plan_facts` 从任务行读；前端只送 `debug_job_id + 当前草稿`。
// 这里把 `gap` 取成一句人话、把 `primary_action` 取成按钮文案。认不出的码
// **原样显示**：那是对端多了一个码，藏起来就没人知道要补这一条（AGENTS #4）。

//: 缺口码 → 一句话。**必须与 `core/agent_plan.GAP_CODES` 逐码对齐**（契约测试钉住）。
//: 句子里带可执行的东西（加什么、点哪里），不解释机制。`{step}` 是**当前步骤名**
//: （搜索 / 详情 / 目录 / 正文），由调用侧（`gapLine` 的第二个参数）传进来——
//: 动作名不点对象的话，没人知道要跑的是哪一步。
const GAP_TEXT = {
  no_engine: "{step}还没跑过：点「从搜索开始调试」",
  engine_error: "本机引擎这次没跑成：查看原因后重试",
  render_unsettled: "{step}的渲染结果还没稳定：等页面加载完再重新调试",
  script_error: "{step}规则脚本执行报错：按报错修改规则，或让 AI 按报错修复",
  rule_missing: "{step}规则还没生成：点「AI 补全」",
  page_not_recorded: "引擎没为{step}记录页面：先把它跑起来",
  no_url: "引擎没请求{step}的页面，也没有可用的上游链接：先检查上一步",
  page_fetch_missing: "页面没取回来：调试{step}再试",
  webview_unsupported: "这一段用到了本机没覆盖的页面能力：改规则绕开它，或在真机上人工核对",
  request_condition: "{step}的请求条件对不上：自动修复会换一种请求方式，引擎通过才写回",
  runtime_missing: "内容在页面运行时里：先用本机渲染取运行时材料",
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
  const gap = (plan && plan.gap) || {};
  const code = String(gap.code || "");
  if (!code) return null;
  const text = (GAP_TEXT[code] || code)
    .replaceAll("{step}", stepLabel || STEP_FALLBACK);
  const detail = String(gap.detail || "");
  return detail ? { code, text, detail } : { code, text };
}

//: 唯一主动作的按钮文案（与 `core.agent_plan.PRIMARY_ACTION_KINDS` 逐码对齐）
export const PRIMARY_ACTION_LABELS = {
  debug: "调试{step}",
  auto_fix: "自动修复",
  ai_assist: "AI 补全",
  rerun: "重新调试{step}",
  edit: "修改{step}规则",
  human: "",
};

const PRIMARY_ACTION_TITLES = {
  debug: "跑一次本机引擎调试取得页面材料",
  auto_fix: "换一种请求条件再复核，引擎通过才写回草稿",
  ai_assist: "让 AI 按当前页面材料补全{step}规则，引擎验收通过才写入草稿",
  rerun: "重新调试{step}，旧结论作废",
  edit: "在当前规则表单里手动修改{step}规则",
  human: "查看页面证据并手动处理",
};

const blockedReasonText = {
  no_model: "还没有配置可用模型：先到设置里配置模型后再用 AI 补全",
  login_wall: "页面要求登录或验证：先完成验证再继续",
  render_unsettled: "页面渲染还没稳定：等页面加载完再重新调试",
  material_mismatch: "当前材料不足以让 AI 写规则：先重新调试取页面",
  no_page: "这一步还没有页面材料：先调试这一步",
  stale: "规则改过，旧结论不作数：先重新调试",
  webview_unsupported: "这一段用到本机不支持的 WebView 能力：改规则绕开或人工核对",
  unknown: "暂时无法判断：先看页面证据或重新调试",
  no_probe_channel: "本机没有可用的取证能力：先检查引擎环境",
  engine_error: "本机引擎这次没跑成：先查看原因，必要时重试",
  script_error: "规则脚本执行报错：按报错修改规则",
};

/**
 * plan.primary_action → 卡片唯一主动作的消费侧视图。
 *
 * 前端不再自己组合 gap / fix / ai / probe：出不出按钮、按钮叫什么、是否调用模型，
 * 全由后端 `primary_action` 决定。`human` 没有可点的按钮，只显示阻塞原因。
 */
export function primaryView(plan, { stepLabel = "" } = {}) {
  const action = (plan && plan.primary_action) || null;
  if (!action) return null;
  const kind = String(action.kind || "");
  if (!kind) return null;
  const step = stepLabel || "该步";
  let label = (PRIMARY_ACTION_LABELS[kind] ?? kind).replaceAll("{step}", step);
  if (kind === "debug" && action.render) {
    label = stepLabel ? `渲染并调试${stepLabel}` : "渲染并调试";
  }
  if (kind === "human") label = "";
  const blockedCode = String(action.blocked_reason_code || "");
  const blockedReason = blockedReasonText[blockedCode] || blockedCode || "";
  let title = (PRIMARY_ACTION_TITLES[kind] || "").replaceAll("{step}", step);
  if (kind === "ai_assist" && action.target === "script") {
    title = `让 AI 按引擎报错修复${step}规则脚本，引擎复跑通过才写入草稿`;
  }
  if (kind === "ai_assist" && action.replace_existing) {
    title = `当前${step}规则未通过验收：AI 会重写本段旧规则并用引擎验收，通过后才回填草稿`;
  }
  if (blockedReason) title = blockedReason;
  return {
    kind,
    action: kind,
    label,
    title,
    blockedReason,
    blockedReasonCode: blockedCode,
    target: String(action.target || ""),
    usesModel: !!action.uses_model,
    replaceExisting: !!action.replace_existing,
    render: !!action.render,
    reasonCode: String(action.reason_code || ""),
  };
}
