// 校验任务（`jvm_run`）的收尾分派——**唯一一份**。
//
// 单条校验与批量校验两条链原来各写一遍 `watchJob` 回调：取状态 → upsertJob →
// `done` 拉原始结果 → `failed/cancelled/unknown` 分派提示 → 刷新。骨架相同、差异
// 只在各自收尾（单条就地回填、批量弹成功提示并重拉），各写一遍必有一处分叉。
//
// 依赖由调用方注入（watchJob / upsertJob），纯分派逻辑不反向 import 状态层。
import { ElMessage } from "element-plus";

import { getJobDetail } from "../api/jobs";

/**
 * 盯住一条校验任务并做终态收尾。返回取消订阅的函数（与 `watchJob` 同形）。
 *
 * @param {object}   o
 * @param {string}   o.jobId
 * @param {Function} o.watchJob    `useJobs().watchJob`
 * @param {Function} o.upsertJob   `useJobs().upsertJob`
 * @param {Function} [o.onStart]   回调一开始（终态处理之前）调用
 * @param {Function} o.onDone      `(detail, res)`：`done` 时已拿到原始结果体（`raw=1`）
 * @param {Function} [o.onFailed]  `(job, status)`：`failed` 的提示按调用方措辞
 * @param {Function} [o.onSettled] 收尾后总会调用（含读取结果失败）
 */
export function watchCheckJob({
  jobId, watchJob, upsertJob, onStart, onDone, onFailed, onSettled,
}) {
  return watchJob(jobId, async (state) => {
    const job = (state && state.job) || {};
    const status = String(job.status || "");
    if (onStart) onStart(status, job);
    upsertJob({ id: jobId, status });
    try {
      if (status === "done") {
        let detail = {};
        try {
          detail = await getJobDetail(jobId, { raw: true });
        } catch (e) {
          ElMessage.error("校验结果读取失败：" + e.message);
          return;
        }
        await onDone(detail, detail.result || {});
      } else if (status === "failed") {
        if (onFailed) onFailed(job, status);
      } else if (status === "cancelled") {
        ElMessage.info("校验已取消");
      } else if (status === "unknown") {
        ElMessage.error(job.error || "任务状态获取失败，请刷新页面");
      }
    } finally {
      if (onSettled) onSettled();
    }
  });
}
