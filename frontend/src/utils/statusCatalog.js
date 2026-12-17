// 任务/阶段/字段状态的**唯一取词处**：码由后端给，词只在这里出。
// 三层不要混：任务稳定态、任务相位、补全字段态。

export const JOB_STATUS_TEXT = {
  pending: "等待开始",
  running: "运行中",
  cancel_requested: "正在取消",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
  unknown: "状态未知",
};

export const JOB_PHASE_TEXT = {
  queued: "等待引擎空闲",
  waiting_readiness: "等待环境检查",
  refreshing_snapshot: "刷新运行快照",
  starting_worker: "准备执行环境",
  starting_gradle: "启动 Gradle",
  preparing_engine: "准备校验引擎",
  starting_daemon: "启动校验 daemon",
  configuring: "配置执行参数",
  compiling: "编译中",
  running_validate: "执行校验",
  isolating_stall: "隔离重跑慢源",
  reading_results: "读取结果",
  saving_results: "写入结果",
  cancel_requested: "正在取消",
  finished: "已结束",
  starting: "正在拉起引擎",
};

import { STEP_LABELS } from "./steps.js";

export const FIELD_STATE_TEXT = {
  // 终态码由后端 `stage_pipeline.field_states` 给：verified / empty / unverified / no_rule / blocked。
  verified: "已验过",
  unverified: "未验证",
  empty: "验过没取到",
  no_rule: "没出规则",
  blocked: "材料不够",
  // 过程态（事件流给，尚未有终态）
  proposed: "验证中",
  pending: "待补全",
  // 旧码：存量结果体里还有，取词保留
  accepted: "已写入",
  pending_engine: "待引擎验证",
  need_material: "需先取材料",
  failed: "未取到",
};

export function jobStatusText(status) {
  return JOB_STATUS_TEXT[String(status || "")] || String(status || "未知");
}

export function jobPhaseText(phase) {
  return JOB_PHASE_TEXT[String(phase || "")] || String(phase || "");
}

/** 任务相位：agent_loop 不套引擎相位，其余按码取词。 */
export function displayJobPhase(row) {
  const phase = String((row && row.phase) || "");
  const kind = String((row && row.kind) || "");
  // agent_loop 不走 JVM lane：queued/starting 是引擎任务的相位，不能套到 AI 补全上
  if (!phase || kind === "agent_loop") return "";
  if (kind === "regenerate_stage") {
    const word = STEP_LABELS[phase];
    return word ? `AI 补全${word}` : jobPhaseText(phase);
  }
  return jobPhaseText(phase);
}

