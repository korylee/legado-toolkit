// 书源导入预览的共用逻辑：状态词表与导入结果提示（**纯函数**，报文请求在
// `api/sources.previewImport`）。两处预览（导入弹窗、仓库导入抽屉）共用这一份——
// 各写各的时候词与兜底已经漂过一次。

export const IMPORT_STATUS_LABELS = {
  new: "新增",
  duplicate: "重复",
  conflict: "规则冲突",
  update: "将覆盖",
  invalid: "无效",
};

export function importStatusLabel(status) {
  return IMPORT_STATUS_LABELS[status] || "未知";
}

export function importStatusType(status) {
  return status === "new"
    ? "success"
    : status === "conflict" || status === "invalid"
      ? "warning"
      : "info";
}

/** 导入成功后的那句统计提示（两处共用，措辞一致）。 */
export function importResultSummary(r) {
  return `新增 ${r.new_count} / 更新 ${r.updated_count || 0} / 重复 ${r.duplicate_count} / 冲突 ${r.conflict_count}`;
}
