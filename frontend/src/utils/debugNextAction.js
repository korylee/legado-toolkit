// 调试结果的下一步动作：把 verdict 与当前运行来源收敛成一个用户可执行动作。
// 这里只决定动作，不重算规则结论；动态层的本机缺口诊断仍由 debugOutlets 负责。
import { debugOutletFor } from "./debugOutlets.js";
import { STEP_LABELS } from "./steps.js";

/** 当前步骤名（搜索 / 详情 / 目录 / 正文）：动作名不点对象，没人知道要跑的是哪一步。 */
function stepWord(step) {
  return STEP_LABELS[String((step || {}).name || "")] || "";
}

/** 「去看该步已有的证据」：只有一个去处（规则页签里那一步的右栏），所以只有一个动作 */
function lookAction(word) {
  return { kind: "workbench", label: word ? `看${word}的结果` : "看结果" };
}

/**
 * @param {Object} step 结果体里的一步（`name` 决定动作名里的对象）
 * @param {string} channel 当前运行来源（jvm）
 * @param {string} layer L1-L5 / ""
 * @param {boolean} stale 规则变更后结论是否过期
 * @returns {{kind: string, label: string} | null}
 */
export function nextDebugAction(step, { channel = "", layer = "", stale = false } = {}) {
  if (!step) return null;
  const word = stepWord(step);
  if (stale) return { kind: "rerun", label: word ? `调试${word}` : "调试" };
  const verdict = step.verdict || (step.ok === false ? "fail" : "");
  if (verdict === "pass") return step.has_notes ? lookAction(word) : null;
  if (verdict === "unknown") {
    return debugOutletFor({ channel, verdict, layer }) || lookAction(word);
  }
  if (verdict === "fail") return lookAction(word);
  return null;
}

export function firstNextDebugAction(steps, options = {}) {
  for (const step of steps || []) {
    const action = nextDebugAction(step, options);
    if (action) return { step, action };
  }
  return null;
}
