// 阶段助手的工作区级状态层：按步骤管理 plan、任务、进度、结果与撤销联动。
//
// 观测只走 `useJobs().watchJob`（引用计数共享同一条 SSE），本件不开定时器；
// 结果应用交给调用方注入的 `applyResult`（SourceEditDialog 提供，负责草稿修订号
// 冲突保护、写入 workspace 与字段高亮）；这里只管状态与任务生命周期。
import { reactive, ref } from "vue";

import { agentPlan, repair, stageAssistant } from "../api/rules";
import { cancelJob, getJobDetail, listJobs } from "../api/jobs";
import { useJobs } from "./useJobs";
import { applyPatchesToSource, normalizeSourceUrl, repairResultChanges } from "../utils/assistant";

export const STAGE_STEPS = ["search", "bookUrl", "toc", "content"];
const TERMINAL = new Set(["done", "failed", "cancelled", "unknown"]);

function blankState() {
  return {
    plan: null,
    planLoading: false,
    planError: "",
    jobId: "",
    jobKind: "",
    jobStatus: "",
    submitting: false,
    result: null,
    applied: false,
    conflict: false,
    error: "",
    hint: "",
    pending: null,
  };
}

const stages = reactive(Object.fromEntries(STAGE_STEPS.map((s) => [s, blankState()])));
const planSeq = new Map();
const planTimers = new Map();
const tracked = new Map();
const lastJob = ref({ id: "", step: "", kind: "" });

const { watchJob, frameOf } = useJobs();

function ensure(step) {
  const key = String(step || "");
  if (!stages[key]) stages[key] = blankState();
  return stages[key];
}

function errText(e) {
  return String((e && e.message) || e || "未知原因");
}

function clearResultFields(st) {
  st.result = null;
  st.applied = false;
  st.conflict = false;
  st.error = "";
  st.hint = "";
  st.pending = null;
}

function liveFor(step) {
  const st = ensure(step);
  const frame = st.jobId ? frameOf(st.jobId) : null;
  const live = (frame && frame.job) || {};
  const status = String(live.status || st.jobStatus || "");
  const running = st.submitting
    || (!!st.jobId && !TERMINAL.has(status));
  return {
    running,
    jobId: st.jobId || "",
    step: String(step || ""),
    kind: st.jobKind || String(live.kind || ""),
    status,
    phase: String(live.phase || ""),
    elapsed_ms: Number(live.elapsed_ms || 0) || 0,
    events: Array.isArray(frame && frame.events) ? frame.events : [],
    job: live,
  };
}

function activeJob() {
  for (const step of STAGE_STEPS) {
    const view = liveFor(step);
    if (view.running) return view;
  }
  return { running: false, jobId: "", step: "", kind: "", status: "", phase: "",
           elapsed_ms: 0, events: [], job: {} };
}

function applyOutcome(step, st, payload) {
  const { applyResult, onApplied, ...plain } = payload;
  st.pending = plain;
  if (typeof applyResult !== "function") {
    st.error = "结果没有可用的草稿回填入口";
    return false;
  }
  let out;
  try {
    out = applyResult(payload);
  } catch (e) {
    out = { applied: false, reason: errText(e) };
  }
  if (out && out.applied) {
    st.applied = true;
    st.conflict = false;
    st.error = "";
    st.pending = null;
    st.hint = payload.kind === "repair"
      ? "已自动修复并回填草稿（未保存）"
      : "AI 补全已通过引擎验收，改动已回填草稿（未保存）";
    if (typeof onApplied === "function") {
      try { onApplied(payload); } catch (e) { /* 复核回调失败不影响已应用的结果 */ }
    }
    return true;
  }
  if (out && out.conflict) {
    st.applied = false;
    st.conflict = true;
    st.error = String(out.reason || "草稿在任务期间已有新改动，结果未自动回填");
    return false;
  }
  st.applied = false;
  st.conflict = false;
  st.error = String((out && out.reason) || "结果没有回填草稿");
  return false;
}

function finishAssistant(step, st, result, ctx) {
  if (!result || !result.ok) {
    st.error = String((result && result.reason) || "AI 补全未通过");
    return;
  }
  if (!result.source || typeof result.source !== "object") {
    st.error = String(result.reason || "AI 补全没有产出可回填的源");
    return;
  }
  applyOutcome(step, st, {
    source: result.source,
    changes: Array.isArray(result.changes) ? result.changes : [],
    step,
    label: "AI 补全",
    kind: "stage_assistant",
    baseRevision: ctx.baseRevision,
    applyResult: ctx.applyResult,
    onApplied: ctx.onApplied,
  });
}

function finishRepair(step, st, result, ctx) {
  const status = String((result && result.status) || "");
  if (status === "already") {
    st.hint = String((result && result.reason) || "这些请求条件已经配置");
    return;
  }
  if (status !== "applied" || !Array.isArray(result.patches)) {
    st.error = String((result && result.reason) || status || "自动修复没有结果");
    return;
  }
  const changes = repairResultChanges(result.patches);
  const nextSource = applyPatchesToSource(ctx.sourceSnapshot || {}, result.patches);
  applyOutcome(step, st, {
    source: nextSource,
    changes,
    step,
    label: "自动修复",
    kind: "repair",
    baseRevision: ctx.baseRevision,
    applyResult: ctx.applyResult,
    onApplied: ctx.onApplied,
  });
}

function track(step, jobId, kind, ctx) {
  if (!jobId || tracked.has(jobId)) return;
  const st = ensure(step);
  const stop = watchJob(jobId, async (state) => {
    const previous = tracked.get(jobId);
    tracked.delete(jobId);
    if (typeof previous === "function") {
      try { previous(); } catch (e) { /* 清理流失败不影响终态处理 */ }
    }
    const status = String((state && state.job && state.job.status) || "");
    st.jobStatus = status;
    if (!TERMINAL.has(status)) return;
    try {
      const detail = await getJobDetail(jobId);
      const result = (detail && detail.result) || null;
      const finalStatus = String((detail && detail.status) || status);
      st.jobStatus = finalStatus;
      st.result = result;
      if (finalStatus !== "done" || !result) {
        st.error = String(
          (state && state.job && state.job.error)
          || (detail && detail.error)
          || (result && result.reason)
          || (finalStatus === "cancelled" ? "任务已取消" : "任务没有返回结果"),
        );
        return;
      }
      if (kind === "repair") finishRepair(step, st, result, ctx);
      else finishAssistant(step, st, result, ctx);
    } catch (e) {
      st.error = "读取结果失败：" + errText(e);
    }
  });
  tracked.set(jobId, stop);
}

async function loadPlan(step, { debugJobId = "", source = null } = {}, { clear = false } = {}) {
  const key = String(step || "");
  if (!key) return;
  const seq = (planSeq.get(key) || 0) + 1;
  planSeq.set(key, seq);
  const st = ensure(key);
  if (clear) {
    st.plan = null;
    st.planError = "";
  }
  st.planLoading = true;
  try {
    const got = await agentPlan({ debug_job_id: debugJobId, step: key, source });
    if (planSeq.get(key) !== seq) return;
    st.plan = got;
    st.planError = "";
  } catch (e) {
    if (planSeq.get(key) !== seq) return;
    st.plan = null;
    st.planError = "判据没取到：" + errText(e);
  } finally {
    if (planSeq.get(key) === seq) st.planLoading = false;
  }
}

function schedulePlan(step, params, delay = 300) {
  const key = String(step || "");
  if (!key) return;
  const old = planTimers.get(key);
  if (old) clearTimeout(old);
  const timer = setTimeout(() => {
    planTimers.delete(key);
    void loadPlan(key, params, { clear: false });
  }, delay);
  planTimers.set(key, timer);
}

/** 用现有 plan 判据找出本次调试结果范围内最早失败的步骤（顺序固定）。 */
async function firstFailedStep({ debugJobId = "", source = null,
                                 steps = STAGE_STEPS } = {}) {
  const keys = (steps || []).filter((step) => STAGE_STEPS.includes(step));
  if (!keys.length || !String(debugJobId || "")) return "";
  try {
    const plans = await Promise.all(keys.map((step) =>
      agentPlan({ debug_job_id: String(debugJobId), step, source })
        .catch(() => null)));
    for (let i = 0; i < keys.length; i++) {
      const plan = plans[i];
      if (!plan) continue;
      const st = ensure(keys[i]);
      st.plan = plan;
      st.planError = "";
      if (plan.gap) return keys[i];
    }
  } catch (e) {
    return "";
  }
  return "";
}

async function startStageAssistant({ step, debugJobId = "", keyword = "", source = null,
                                     baseRevision = null, applyResult = null,
                                     onApplied = null, fields = null }) {
  const st = ensure(step);
  if (st.submitting || liveFor(step).running) return "";
  clearResultFields(st);
  st.submitting = true;
  let submitted;
  try {
    submitted = await stageAssistant({
      source,
      stage: step,
      debug_job_id: String(debugJobId || ""),
      keyword: String(keyword || ""),
      ...(Array.isArray(fields) && fields.length ? { fields: fields.map(String) } : {}),
    });
  } catch (e) {
    st.submitting = false;
    st.error = "AI 补全提交失败：" + errText(e);
    return "";
  }
  const jobId = String((submitted && submitted.job_id) || "");
  if (!jobId) {
    st.submitting = false;
    st.error = "没有拿到任务号，AI 补全没跑起来";
    return "";
  }
  st.submitting = false;
  st.jobId = jobId;
  st.jobKind = "stage_assistant";
  st.jobStatus = "pending";
  lastJob.value = { id: jobId, step, kind: "stage_assistant" };
  track(step, jobId, "stage_assistant", {
    baseRevision, sourceSnapshot: source, applyResult, onApplied,
  });
  return jobId;
}

async function startRepair({ step, debugJobId = "", keyword = "", source = null,
                             baseRevision = null, applyResult = null,
                             onApplied = null }) {
  const st = ensure(step);
  if (st.submitting || liveFor(step).running) return "";
  clearResultFields(st);
  st.submitting = true;
  let submitted;
  try {
    submitted = await repair({
      source,
      stage: step,
      debug_job_id: String(debugJobId || ""),
      keyword: String(keyword || ""),
    });
  } catch (e) {
    st.submitting = false;
    st.error = "自动修复提交失败：" + errText(e);
    return "";
  }
  const jobId = String((submitted && submitted.job_id) || "");
  if (!jobId) {
    st.submitting = false;
    st.error = "没有拿到任务号，自动修复没跑起来";
    return "";
  }
  st.submitting = false;
  st.jobId = jobId;
  st.jobKind = "repair";
  st.jobStatus = "pending";
  lastJob.value = { id: jobId, step, kind: "repair" };
  track(step, jobId, "repair", {
    baseRevision, sourceSnapshot: source, applyResult, onApplied,
  });
  return jobId;
}

async function resume({ debugJobId = "", steps = STAGE_STEPS, source = null,
                        baseRevision = null, applyResult = null,
                        onApplied = null } = {}) {
  try {
    const page = await listJobs({ status: "active", kinds: "stage_assistant,repair" });
    const wantDebug = String(debugJobId || "");
    const wantUrl = normalizeSourceUrl(source && source.bookSourceUrl);
    for (const row of (page && page.items) || []) {
      if (!row || !row.id) continue;
      const step = String(row.subject_stage || "");
      if (!step || !steps.includes(step)) continue;
      if (wantDebug) {
        if (String(row.subject_debug_job_id || "") !== wantDebug) continue;
      } else if (!wantUrl
        || normalizeSourceUrl(row.source_url_raw) !== wantUrl) continue;
      if (wantUrl && row.source_url_raw
        && normalizeSourceUrl(row.source_url_raw) !== wantUrl) continue;
      if (tracked.has(row.id)) continue;
      const st = ensure(step);
      if (st.jobId !== row.id && liveFor(step).running) continue;
      const kind = String(row.kind || "");
      if (!kind) continue;
      st.jobId = row.id;
      st.jobKind = kind;
      st.jobStatus = String(row.status || "running");
      st.submitting = false;
      clearResultFields(st);
      lastJob.value = { id: row.id, step, kind };
      track(step, row.id, kind, {
        baseRevision, sourceSnapshot: source, applyResult, onApplied,
      });
    }
  } catch (e) {
    return null;
  }
  return true;
}

async function cancel(step) {
  const st = ensure(step);
  const jobId = st.jobId;
  if (!jobId) return false;
  try {
    await cancelJob(jobId);
    return true;
  } catch (e) {
    st.error = "取消失败：" + errText(e);
    return false;
  }
}

function cancelActive() {
  const active = activeJob();
  if (!active.jobId || !active.step) return false;
  return cancel(active.step);
}

function forceApply(step, applyResult, onApplied = null) {
  const st = ensure(step);
  const pending = st.pending;
  if (!pending) return false;
  const fn = typeof applyResult === "function" ? applyResult : pending.applyResult;
  return applyOutcome(step, st, {
    ...pending, force: true, applyResult: fn, onApplied,
  });
}

function markUndone(step) {
  const st = ensure(step);
  st.applied = false;
  st.result = null;
  st.conflict = false;
  st.error = "";
  st.pending = null;
  st.hint = "已撤销本次修改";
}

function resetResults() {
  for (const step of Object.keys(stages)) {
    if (liveFor(step).running) continue;
    clearResultFields(stages[step]);
  }
}

/** 重开工作区/换源：清掉所有已结束步骤的旧计划与任务身份，仍在跑的那条保留。 */
function resetInactive() {
  for (const step of Object.keys(stages)) {
    if (liveFor(step).running) continue;
    Object.assign(stages[step], blankState());
  }
}

export function useStageAssistant() {
  return {
    stateFor: ensure,
    jobView: liveFor,
    activeJob,
    lastJobInfo: () => lastJob.value,
    loadPlan,
    schedulePlan,
    firstFailedStep,
    startStageAssistant,
    startRepair,
    resume,
    cancel,
    cancelActive,
    forceApply,
    markUndone,
    resetResults,
    resetInactive,
  };
}
