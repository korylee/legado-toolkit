// 「下一步做什么」的**消费侧**取词。
//
// 判据一份在 `core/agent_plan.build_plan`（后端只出缺口码与动作种类），事实由后端
// `backend/jobs/plan_facts` 从任务行读；前端只送 `debug_job_id + 当前草稿`。
// 这里做两件事：`gapLine(plan)` 按缺口码取一句人话，`fixView(plan)` 按 fix.kind
// 给出动作与按钮文案。认不出的码**原样显示**：那是对端多了一个码，藏起来就没人
// 知道要补这一条（AGENTS #4）。两个 AI 模式（补字段 / 整段替换）都收进同一个
// 「AI 补全」动作，不再各起一个业务按钮名。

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
  const code = String(((plan || {}).gap || {}).code || "");
  if (!code) return null;
  const text = (GAP_TEXT[code] || code)
    .replaceAll("{step}", stepLabel || STEP_FALLBACK);
  return { code, text };
}

//: fix.kind → 前端执行动作。**必须与 `core.agent_actions.fix_kinds()` 逐码对齐**
//: （契约测试钉住）：后端只出码，动作和文案都在这一层。
export const FIX_ACTIONS = {
  edit_rule: "ai_fill",
  run_debug: "run_debug",
  rerun: "rerun",
  autofix: "autofix",
  regenerate_stage: "ai_fill",
};

const FIX_TEXT = {
  edit_rule: "AI 补全{step}",
  run_debug: "开始调试{step}",
  rerun: "重新调试{step}",
  autofix: "自动修复",
  regenerate_stage: "AI 补全{step}",
};

const FIX_TITLES = {
  edit_rule: "让 AI 按当前页面材料补全{step}规则",
  run_debug: "跑一次调试取得页面材料",
  rerun: "重新调试{step}，旧结论作废",
  autofix: "换一种请求条件再复核，引擎通过才写回草稿",
  regenerate_stage: "当前{step}规则未通过验收：AI 会重写本段旧规则并用引擎验收，通过后才回填草稿",
};

/**
 * plan.fix → 可执行动作与按钮文案（消费侧唯一一份）。
 *
 * `stepLabel` 是当前步骤中文名（搜索/详情/目录/正文）：文案要带对象，界面才知道
 * 跑的是哪一段。没有步骤名时，AI 类动作只给通用词「AI 补全」。
 */
export function fixView(plan, { stepLabel = "" } = {}) {
  const fix = (plan && plan.fix) || null;
  const kind = String((fix && fix.kind) || "");
  if (!kind) return null;
  const step = stepLabel || STEP_FALLBACK;
  const rawLabel = FIX_TEXT[kind] || kind;
  const isAi = kind === "edit_rule" || kind === "regenerate_stage";
  const label = isAi && !stepLabel
    ? "AI 补全"
    : rawLabel.replaceAll("{step}", step);
  const titleStep = stepLabel || "当前步骤";
  return {
    kind,
    action: FIX_ACTIONS[kind] || "",
    label,
    title: (FIX_TITLES[kind] || "").replaceAll("{step}", titleStep),
    fix,
  };
}
