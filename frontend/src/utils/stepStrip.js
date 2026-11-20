// 步骤条的判据：条目从哪来、圆点什么色、芯片写什么。**唯一一份**——调试工作台与编辑页
// 共用；两处各写一份的话，同一次调试在两个界面上会显示不同的颜色与结论（同 P1 那条「判据
// 收成一份」的错，两边单看都对，最难发现）。
//
// 纯函数：不 import vue、不调 API，node 测试直接驱动。

import { STEP_LABELS } from "./steps.js";
import { statusLabel } from "./debugCompare.js";
import { stepResult } from "./debugStepResult.js";

/** 三态圆点：fail 红 / unknown 灰 / pass 且有附注 黄 / 纯 pass 绿。
 *  **没有 verdict 就不给颜色**——`stepResult` 会把它兜底成 "unknown"（那是显示默认值，
 *  不是事实），照抄会让「这一步没跑过」显示成「判定不出来」，缺 verdict 时的绿点更糟。 */
export function dotClass(step) {
  if (!step) return "";
  const verdict = String(step.verdict || "").trim();
  if (!verdict) return "";
  if (verdict === "fail") return "err";
  if (verdict === "unknown") return "unknown";
  return step.has_notes ? "warn" : "ok";
}

export function verdictLabel(verdict) {
  return { pass: "通过", fail: "失败", unknown: "无法判定" }[verdict] || "";
}

export function verdictTagType(verdict, hasNotes = false) {
  if (verdict === "fail") return "danger";
  if (verdict === "unknown") return "info";
  if (verdict === "pass") return hasNotes ? "warning" : "success";
  return "info";
}

export function diffTagType(status) {
  return (
    { regressed: "danger", changed: "warning", moved: "info", new: "success" }[
      status
    ] || "info"
  );
}

/**
 * 把步骤列表拼成步骤条要的条目（渲染层不再自己判断）。
 *
 * - `verdict` 只认步骤**自己带的**那个（`stepResult` 的 "unknown" 是显示默认值，不是事实）：
 *   没跑过的步骤不挂芯片，也不给圆点；
 * - `reason` 作为悬停原因；
 * - `diff` 只有「与上次相比有变化」才给芯片：`same` 不挂，否则四个步骤全挂一枚彩条。
 *
 * @param {{steps?: Array, diffByName?: Object, labels?: Object}} input
 */
export function stripItems({ steps = [], diffByName = {}, labels = STEP_LABELS } = {}) {
  const list = Array.isArray(steps) ? steps : [];
  const diff = diffByName && typeof diffByName === "object" ? diffByName : {};
  return list
    .filter((s) => s && String(s.name || "").trim())
    .map((s) => {
      const name = String(s.name);
      const sum = stepResult(s);
      const verdict = String(s.verdict || "").trim();
      const change = diff[name];
      return {
        name,
        label: labels[name] || name,
        title: String(sum.reason || "").trim(),
        dot: dotClass(s),
        verdict: verdict
          ? { label: verdictLabel(verdict),
              type: verdictTagType(verdict, !!s.has_notes) }
          : null,
        diff: change && change.status !== "same"
          ? { label: statusLabel(change.status), type: diffTagType(change.status) }
          : null,
      };
    });
}