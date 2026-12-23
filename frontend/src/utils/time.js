// 时间显示的小工具（补零、时钟串、本地时间戳）。三处各写一份的只有这几个函数，
// 抽出来是为了避免输出格式各不相同（「10:5:3」/「10:05:03」）。

/** 两位补零。 */
export function pad2(n) {
  return String(n).padStart(2, "0");
}

/** Unix 秒 → `HH:MM:SS`；没时间给 `--:--:--`（日志/时间线的占位）。 */
export function clockText(ts) {
  if (!ts) return "--:--:--";
  const d = new Date(ts * 1000);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/** Date → `YYYY-MM-DD HH:MM:SS`（本地时间，与任务行的 `updated_at` 同形）。 */
export function stampOf(d = new Date()) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} `
    + `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}
