// 「取消任务」这一套动作的**唯一一份**：确认框（后果说明按 kind 取词）→ 请求 → 提示。
// 任务中心行内、明细弹窗头部、壳顶 alert 三处都在做同一件事，各写一遍时文案迟早分叉。
import { ElMessage, ElMessageBox } from "element-plus";

import { cancelJob } from "../api/jobs";
import { jobCancelHint } from "../utils/jobs";

/** 带确认的取消。返回 true = 已发出取消请求；false = 用户退回或失败（失败已提示）。 */
export async function cancelJobWithConfirm(id, kind) {
  try {
    await ElMessageBox.confirm(jobCancelHint(kind), "取消任务", {
      type: "warning", confirmButtonText: "取消任务", cancelButtonText: "返回",
    });
  } catch (e) {
    return false;                         // 退回：什么都没发生
  }
  try {
    await cancelJob(id);
    ElMessage.success("已请求取消任务");
    return true;
  } catch (e) {
    ElMessage.error("取消任务失败：" + e.message);
    return false;
  }
}
