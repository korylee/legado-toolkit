import { api } from "./client";

// 本机引擎调试（S5-A4）：**App 的真引擎跑在本机**（Robolectric 里跑 App 源码），
// 提交即返回任务号、结果从任务明细取。下面调试入口一律**对象传参**：形参七八个，
// 位置传参在 JS 下不设防——801a0ec 曾整体右移一位（signal 位吃到 "auto"，
// fetch 当场抛 TypeError）。
//
// **这是一次提交**：返回 `{job_id}`（调试已经是任务，kind="jvm_debug"），过程与结果
// 都从那一条观测流里看（`useJobs.watchJob`），跑完的返回体在 `getJobDetail(job_id)`
// ——`source` 为 `"jvm"`，抽屉与卡片直接消费。
//
// cookie 留空就按源 URL 从**我们自己的浏览器 profile** 读登录态（A3）：登录墙的源先跑
// `scripts/jvm_login.py` 在那个 profile 里登一次，之后自动带上。
//
// cache 只管**我们补抓的那几页**。
//
// target + query 语义化入参：key 由后端 `core/debug_keys` 拼装，前端不拼。
//
// timeout **不传**（null）就由后端按段取（`debug.stage_timeout` / `debug.chain_timeout`）
// ——默认值只有后端一份（AGENTS #8）；前端曾经写死 60，与桥的渲染上限同值、互相掐死。
export const jvmDebug = ({
  source,
  target,
  query,
  timeout = null,
  cookie = "",
  cache = "auto",
  replay = "",
  render = false,
  signal = null,
}) =>
  api.post(
    "/rules/jvm-debug",
    {
      source, target, query, cookie, cache,
      ...(render ? { render: true } : {}),
      ...(timeout == null ? {} : { timeout }),
      // 回放：给产物名字就不拉引擎（见 `core.jvm_debug.replay_launcher`）
      ...(replay ? { replay } : {}),
    },
    signal ? { signal } : {},
  );

// 规则域的结构事实（规则组 → 求值步骤）。判据的唯一一份在 core/verify.py，
// 前端抄一份的话后端改了求值位置就静默判错新鲜度。
export const rulesMeta = () => api.get("/rules/meta");

// 轻量验证（rule_try）：拿这一步的整页 HTML 直跑一条建议规则（不跑调试链，
// 秒级），返回 {ok, values, count, error, via}。只回答「选不选得中」，
// 不替代整步验收（AGENTS #3）。只报引用 {job_id, step, rule}，材料在后端。
//: 某个源**最近一次成功的调试**（页面材料 + 各步地址）。编辑页的快验 / AI 补全 /
//: 「从正文起跑」都要它——那些动作的材料挂在调试任务行上，编辑页没有任务号。
//: 没有就给空 `job_id`（**不是错误**）：调用方据此提示「先跑一次调试」。
export const lastDebug = (sourceUrl) =>
  api.get("/rules/last-debug?source_url=" + encodeURIComponent(sourceUrl || ""));

export const ruleTry = (body) =>
  api.post("/rules/rule-try", body);

// 这一步页面的 DOM 大纲（缩进树）：人写选择器要看标签/class/层级，而不是 30 万
// 字符原文。判据在后端 `core.repair.evidence.dom_outline`（AI 提示词同一份实现），
// 前端不解析 HTML 造第二份。返回 {text, truncated, max_lines}。
export const ruleOutline = (body) =>
  api.post("/rules/outline", body);

// 首屏「下一步做什么」的唯一判据（`core/agent_plan`）：前端只送引用（debug_job_id +
// 当前草稿），后端从任务行读事实、只回缺口码与动作种类，中文句子在消费侧按码取词。
export const agentPlan = (body) =>
  api.post("/rules/agent-plan", body);

// 图片地址探测（按需/调试后）：后端统一走源代理、站点根 Referer 候选与 header 合并。
// body: { source, content, page_url }；返回 {verdict,note,required_header,merged_header,header_error,evidence}
export const imageProbe = (body) =>
  api.post("/rules/image-probe", body);

// 把探测给出的请求头落进源（唯一实现 `core.header_apply`：图片级优先，写不了才写源级）。
// body: { source, content, page_url, required_header }；返回 {status,scope,written,changed,source,reason}
export const applyHeader = (body) =>
  api.post("/rules/apply-header", body);

// 一步的请求条件修复：**提交任务**（kind="repair"），过程与候选走任务事件流，
// 终态用 `getJobDetail(job_id).result` 取补丁（`patches`），前端按 path 落草稿。
// 没有同步旁路：同一件事只留任务这一条观测与结论路径。
export const repair = (body) =>
  api.post("/rules/repair", body);

// Agent 循环（一轮）：**AI 段是一次任务**——提交后返回 {job_id}，过程从那条观测流
// 看（events 里有 ai_family / ai_try / ai_accepted / ai_failed），模型调用的输入输出
// 落该任务的 llm.jsonl（`/api/jobs/{id}/llm-calls`）。跑完的结果体走 getJobDetail。
// use_ai=false 时仍是免费段的同步返回（纯计算，秒级）。花钱动作，用户显式点击触发。
export const agentLoop = (body) =>
  api.post("/rules/agent-loop", body);

// **一键生成源**：给一个带关键词的搜索页地址，四段（搜索 → 详情 → 目录 → 正文）
// 逐步 AI 补全、每段落规则后重跑验收，任一段不过就停在那里。
// 返回 {job_id}：四段串起来几十秒到几分钟，过程走那条观测流（事件里带 `stage`：
// stage_started / stage_ai_started / stage_rules_applied / stage_verified /
// stage_failed / stage_retry / generate_done），终态在 getJobDetail 的 result
// （{passed, stop_reason, stages[], source}）。
export const generateSource = (body) =>
  api.post("/rules/generate-source", body);

// **AI 补全的整段模式**（内部 kind=regenerate_stage）：以当前草稿源为种子重跑目标段，
// 清掉本段旧规则并由引擎复跑验收。前端与「AI 补全」共用一个业务入口，不再单独出按钮。
// 提交即返回 {job_id}；终态结果体在 getJobDetail：{ok, stage, reason, source?, fields}；
// 只有 ok 且带 source 才回填草稿（不保存）。
export const regenerateStage = (body) =>
  api.post("/rules/regenerate-stage", body);

// 这次 AI 补全用过的模型调用（摘要列表；全文按 seq 单取 `/llm-calls/{seq}`）。
export const jobLlmCalls = (jobId, after = 0) =>
  api.get(`/jobs/${jobId}/llm-calls?after=${after}`);

export const jobLlmCallDetail = (jobId, seq) =>
  api.get(`/jobs/${jobId}/llm-calls/${seq}`);
