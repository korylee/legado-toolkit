// 阶段助手卡片用的纯函数：阶段进度、补丁应用与结果展示。文案在消费侧。
export const ASSISTANT_PHASE_TEXT = {
  starting: "准备中",
  reading_material: "读取页面材料",
  proposing_rules: "生成规则候选",
  applying_rules: "写入规则",
  verifying: "引擎验收",
  retrying: "重试",
};

const TERMINAL = new Set(["done", "failed", "cancelled", "unknown"]);
const ACTIVE = new Set(["pending", "running", "cancel_requested"]);

/** 事件账本 → 卡片进度行：[{code,label,attempt,state}]。 */
export function assistantProgress(events = [], jobStatus = "") {
  const rows = [];
  for (const ev of Array.isArray(events) ? events : []) {
    if (!ev || String(ev.entity || "") !== "assistant") continue;
    const to = String(ev.to || "");
    const data = (ev.data && typeof ev.data === "object") ? ev.data : {};
    if (to === "running") {
      const code = String(data.code || "");
      if (!code) continue;
      rows.push({
        code,
        label: ASSISTANT_PHASE_TEXT[code] || code,
        attempt: Number(data.attempt || 0) || 0,
        state: "active",
      });
    } else if (to === "done" || to === "failed") {
      for (const row of rows) if (row.state === "active") row.state = "done";
      rows.push({ code: to, label: to === "done" ? "完成" : "未通过",
                  attempt: 0, state: to, terminal: true });
    }
  }
  // 只有最后一条 active 是当前进行中的，前面的算已走过
  let lastActive = -1;
  rows.forEach((row, index) => { if (row.state === "active") lastActive = index; });
  rows.forEach((row, index) => {
    if (row.state === "active" && index !== lastActive) row.state = "done";
  });
  if (jobStatus && TERMINAL.has(jobStatus) && !ACTIVE.has(jobStatus)) {
    for (const row of rows) {
      if (row.state === "active") row.state = jobStatus === "failed" ? "failed" : "done";
    }
  }
  return rows;
}

/** 补丁列表（repair 结果）→ 前端统一 changes 形状。 */
export function repairResultChanges(patches = []) {
  return (Array.isArray(patches) ? patches : [])
    .filter((p) => p && String(p.path || "").trim())
    .map((p) => ({
      path: String(p.path),
      before: String(p.before ?? ""),
      after: String(p.after ?? ""),
      kind: "update",
    }));
}

/** 把点分路径补丁应用到源副本（不改入参）。 */
export function applyPatchesToSource(source, patches = []) {
  const out = JSON.parse(JSON.stringify(source || {}));
  for (const patch of Array.isArray(patches) ? patches : []) {
    const path = String((patch && patch.path) || "").trim();
    if (!path) continue;
    const parts = path.split(".").filter(Boolean);
    if (!parts.length) continue;
    let cur = out;
    for (let i = 0; i < parts.length - 1; i++) {
      const key = parts[i];
      if (!cur[key] || typeof cur[key] !== "object" || Array.isArray(cur[key])) {
        cur[key] = {};
      }
      cur = cur[key];
    }
    cur[parts[parts.length - 1]] = String(patch.after ?? "");
  }
  return out;
}

/** 与后端 `core.loader._normalize_url` 同口径：比对源 URL 前两侧都归一。 */
export function normalizeSourceUrl(url) {
  return String(url || "").trim().replace(/\/+$/, "").toLowerCase();
}

/** 改动前后值的单行展示文本。 */
export function formatChangeValue(value) {
  if (value === null || value === undefined) return "（空）";
  if (typeof value === "object") {
    try { return JSON.stringify(value); } catch (e) { return String(value); }
  }
  const text = String(value);
  if (!text) return "（空）";
  return text.length > 160 ? text.slice(0, 157) + "…" : text;
}
