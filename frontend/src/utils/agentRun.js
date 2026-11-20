// AI 补全这一轮的事实 → 界面词与逐字段状态。**唯一一份**（对标 utils/jobTimeline）。
//
// 后端只给码与事实（`core/agent_loop` 的 `ai_family` / `ai_try` / `ai_accepted` /
// `ai_failed` / `ai_family_failed` / `ai_done`），这里负责说成人话并归并成一行一字段。
// 两处读者：AI 补全弹窗（逐字段四态）与规则页签的字段行（写回输入框）。抄成两份的后果
// 不是报错，是分歧正好落在不报错的那一侧。
// 带扩展名是刻意的：本件被 `agentRun.test.js` 直接用 `node --test` 加载，Node 的
// ESM 解析不补扩展名（Vite 两种都认）——省掉它，测试会死在 import 解析而不是断言。
import { RULE_FIELD_DEFS, AUTOFILL_RULE_FIELDS, STEP_LABELS } from "./steps.js";

/** 后端字段键（FILL_SPECS 蛇形键）→ 中文名：「书名」。
 *
 * 词表只有 `RULE_FIELD_DEFS` 一份：按它的 `key`（= FILL_SPECS 的蛇形键）认，取标签
 * 末段——弹窗表头已经说了是哪一步，字段名再带一次步名就是复述。认不出的键**原样
 * 透出**，不编。
 *
 * **不带 step 查是安全的，因为重复的键只有 `name`**（搜索步与详情步各一行），而两处
 * 标签末段都是「书名」。将来若某个重复键的两步标签末段不再相同，这里必须改成按 step
 * 过滤——否则会显示另一步的叫法，且不报错。
 */
export function fieldLabelOf(field) {
  const key = String(field || "");
  for (const def of RULE_FIELD_DEFS) {
    if (def.key !== key) continue;
    const parts = String(def.label || "").split(" · ");
    return parts[parts.length - 1] || key;
  }
  return key;
}

//: 材料不够时的下一步（码的取值域是后端 `core.material.MATERIALS` 的 `next_step`，
//: 由 `blocked_next()` 取出；逐项比对钉在 `tests/test_jvm_debug_contract.py`）。
//: 文案在消费侧，后端只出码（AGENTS #24④）。
export const NEXT_STEP_TEXT = {
  render_first: "先取渲染材料（要浏览器跑过才有内容）",
  drop_script: "先去掉页面脚本（要看结构得让 DOM 回来）",
};

/** 后端字段键 → 写入草稿的规则字段路径（`name` → `ruleBookInfo.name`）。 */
export function ruleFieldOf(step, field) {
  return (AUTOFILL_RULE_FIELDS[step] || {})[field] || "";
}

/** 规则字段路径 → 后端字段键（写入落点表 `AUTOFILL_RULE_FIELDS` 的唯一反查）。 */
export function autofillKeyOf(step, ruleField) {
  const map = AUTOFILL_RULE_FIELDS[step] || {};
  return Object.keys(map).find((k) => map[k] === ruleField) || "";
}

/** 事件账本里的**过程行**取词（`formatTimelineEvent` 的 `ai_*` 分支共用这一份）。
 *
 * 只认 `core/agent_loop` 真会发的码；认不出的原样透出，不伪装成已知项。
 * `tone` 与 jobTimeline 同域：info | warn | error。
 */

function agentStateLine(ev) {
  const data = (ev.data && typeof ev.data === "object") ? ev.data : {};
  const entity = String(ev.entity || "");
  const to = String(ev.to || "");
  const field = ev.field || data.field || "";
  const step = ev.stage || data.step || "";
  if (entity === "ai_call") {
    if (to === "running") {
      const fields = (data.fields || []).map(fieldLabelOf).join("、");
      const where = step ? `（${STEP_LABELS[step] || step}）` : "";
      return fields ? { text: `AI 补全开始${where}：${fields}`, tone: "info" }
        : { text: `AI 补全开始${where}：这一步全部字段`, tone: "info" };
    }
    if (to === "done") {
      const parts = [`写入 ${data.written ?? "?"} 条`, `模型 ${data.model_calls ?? "?"} 次`,
        `快验 ${data.rule_tries ?? "?"} 次`];
      return { text: `AI 补全结束：${parts.join(" · ")}`, tone: data.stop ? "warn" : "info" };
    }
    if (to === "failed") return { text: `模型调用失败：${data.reason || "原因未记录"}`, tone: "error" };
  }
  if (entity === "candidate") {
    const who = fieldLabelOf(field);
    if (to === "tried") {
      const count = Number(data.count || 0);
      return data.ok ? { text: `${who}：这条规则取到 ${count} 条`, tone: "info" }
        : { text: `${who}：这条规则取不到（${data.error || "原因未记录"}）`, tone: "warn" };
    }
    if (to === "accepted") return { text: `${who}：已写入`, tone: "info" };
    if (to === "blocked") {
      const next = NEXT_STEP_TEXT[ev.reason_code] || "";
      return { text: `${who}：${next || "材料还不够"}`, tone: "warn" };
    }
    if (to === "derived") return { text: `${who}：已按 webJs 输出派生规则`, tone: "info" };
    if (to === "skipped") return { text: `${who}：候选跳过${data.reason ? "：" + data.reason : ""}`, tone: "warn" };
    if (to === "weak") return { text: `${who}：证据不足`, tone: "warn" };
  }
  return { text: `${entity}.${to}`, tone: "info" };
}

export function agentEventLine(ev = {}) {
  if (ev && ev.entity) return agentStateLine(ev);
  return { text: String((ev && ev.kind) || ""), tone: "info" };
}

/** 一轮的事件账本 → 逐字段状态（`{field, label, state, tries, count, error, rule}`）。
 *
 * 状态判据（**只有这一份**）：
 *   accepted  `ai_accepted` 落到这个字段，且快验答得忠实——规则写进去了、验过了；
 *   pending_engine  `ai_accepted` 但快验答不了（材料种类 × 规则形态不匹配）——规则写了，
 *             还没被引擎验收，不能显示成「已写入」（D1：快验只有否决权）；
 *   failed    `ai_failed`，或者 `ai_try` 过但没被接受——都是「这条取不到」；
 *   need_material  结果是「材料不够」：不是取不到，是**先要做一步**（给的是动作）；
 *   proposed  有 `ai_try` 但还没有结论；
 *   pending   一个事件都没提到——待补全。
 * 没有事件的字段不编状态：`fields` 由调用方给（首屏要显示全部字段），没人提过就是
 * pending，而不是从「没有失败」推出来的 accepted。
 */
//: 逐字段四态的取词与配色（**唯一一份**）：明细弹窗与工作台里的内联过程条都读它。
//: 状态码由 `foldAgentFields` 产出，这里是给用户看的那一层。
import { FIELD_STATE_TEXT } from "./statusCatalog.js";

export const STATE_TEXT = FIELD_STATE_TEXT;
//: Element Plus 的 el-tag 只认 primary|success|info|warning|danger 五档；
//: 「验证中」没有语义词，落 info（中性）；「待引擎验收」与「先取材料」用 warning——
//: 前者规则落了但结论没出，后者不是失败而是下一步动作。
export const STATE_TONE = {
  accepted: "success",
  pending_engine: "warning",
  need_material: "warning",
  failed: "danger",
  proposed: "info",
  pending: "info",
};

export function foldAgentFields(events, fields) {
  const wanted = (Array.isArray(fields) ? fields : []).map(String);
  const order = wanted.length ? wanted : [];
  const byField = new Map(order.map((f) => [f, {
    field: f, label: fieldLabelOf(f), state: "pending",
    tries: 0, count: 0, error: "", rule: "",
  }]));
  const row = (field) => {
    const key = String(field || "");
    if (!key) return null;
    if (!byField.has(key)) {
      // 事件里出现了调用方没列出的字段：照实收下（宁多不丢），排在后面
      byField.set(key, { field: key, label: fieldLabelOf(key), state: "pending",
        tries: 0, count: 0, error: "", rule: "" });
    }
    return byField.get(key);
  };
  for (let ev of Array.isArray(events) ? events : []) {
    if (!ev) continue;
    const data = (ev.data && typeof ev.data === "object") ? ev.data : {};
    const entity = String(ev.entity || "");
    const to = String(ev.to || "");
    if (entity === "candidate") {
      const target = row(ev.field || data.field);
      if (!target) continue;
      if (to === "tried") {
        target.tries += 1;
        if (data.ok) {
          target.count = Number(data.count || 0);
          if (target.state === "pending") target.state = "proposed";
        } else {
          target.error = String(data.error || "");
        }
      } else if (to === "accepted") {
        target.state = data.pending_engine ? "pending_engine" : "accepted";
        target.rule = String(data.rule || target.rule);
        target.count = Number(data.count || target.count || 0);
        target.error = "";
      }
      continue;
    }
  }
  return [...byField.values()];
}


/** 事件行 + 结果体外层合并：事件里没有 candidate 的字段（尤其 content 由 @js:result 派生）
 * 仍要显示结果体里的规则/结论，不能因为「流里有事件」就把结果体整份丢掉。 */
export function mergeResultRows(events, result, fields) {
  const rows = foldAgentFields(events, fields);
  if (!result) return rows;
  const resultRows = resultAgentFields(result, fields);
  const byField = new Map(rows.map((r) => [r.field, r]));
  for (const rr of resultRows) {
    const target = byField.get(rr.field);
    if (!target) continue;
    if (target.state === "pending" || target.state === "proposed") {
      target.state = rr.state;
      target.rule = rr.rule;
      target.count = rr.count;
      target.error = rr.error;
    }
  }
  return rows;
}

/** 结果体兜底：事件漏了（流接晚了）也要给出同样的四态，外加**再补哪些字段**。
 *
 * 与 `foldAgentFields` 同一套状态判据，输入从事件换成 `run_loop` 的返回行：
 * `rule` + `pending_engine` = pending_engine（落了、快验测不了）；`rule` + `try_result.ok`
 * = accepted；`ai_failed` / `reason` = failed。
 * 规则文本也带出来——调用方据此把验过的提议落进草稿。
 */
export function resultAgentFields(result, fields) {
  const given = Array.isArray(fields) ? fields : [];
  const fromResult = ((result && result.fields) || [])
    .map((row) => String((row && row.field) || ""))
    .filter(Boolean);
  const out = foldAgentFields([], Array.from(new Set([...given.map(String), ...fromResult])));
  const index = new Map(out.map((r) => [r.field, r]));
  for (const row of (result && result.fields) || []) {
    const target = index.get(String(row.field || ""));
    if (!target) continue;
    const checked = row.try_result || null;
    const passed = !!(checked && checked.ok && row.rule);
    if (row.rule && (row.pending_engine || (checked && checked.unfaithful))) {
      target.state = "pending_engine";
      target.rule = String(row.rule);
      target.count = 0;
      target.error = "";
    } else if (passed) {
      target.state = "accepted";
      target.rule = String(row.rule);
      target.count = Number(checked.count || 0);
      target.error = "";
    } else if (row.rule || row.ai_failed || row.reason) {
      // 有规则却没验过（或验了没选中）、或者根本没出规则：都是「这一行没补上」。
      // 单独一个 `rule` 不能算补上——落进输入框的必须是验过的（同 agent_loop 的纪律）
      target.state = "failed";
      target.rule = "";
      // 材料不够是**可执行的下一步**，不是「取不到」：照实标出来，界面给的是动作
      if (row.fail_code === "need_material") target.state = "need_material";
      target.error = String(row.reason || (checked && checked.error) || "这条规则没选中");
    }
  }
  return out;
}

/** 这一轮该「再补」的字段（还没取到、也没有正在跑）：空数组 = 不渲染那个按钮。 */
export function retryFields(rows) {
  return (Array.isArray(rows) ? rows : [])
    .filter((r) => r && (r.state === "failed" || r.state === "pending") && r.field)
    .map((r) => r.field);
}

/** 预算触顶与整体停止原因（`ai_done.stop` 与结果体的 `budget` 是同一件事的两处证据）。 */
export function agentBudgetNotes(result) {
  const budget = (result && result.budget) || {};
  const parts = [];
  if (budget.model_stop) parts.push(String(budget.model_stop));
  if (budget.model_limit_reached) parts.push("模型提议次数已用完");
  if (budget.try_limit_reached) parts.push("验证次数已用完");
  return parts;
}
