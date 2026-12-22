<!-- 步骤助手卡片：当前步骤的状态、唯一主动作、运行进度、结果与撤销。 -->
<script setup>
import { computed, ref } from "vue";
import { formatChangeValue } from "../utils/assistant";

const props = defineProps({
  stepLabel: { type: String, default: "" },
  heading: { type: String, default: "" },
  diagnosis: { type: Object, default: null },
  action: { type: Object, default: null },
  planLoading: { type: Boolean, default: false },
  planError: { type: String, default: "" },
  job: { type: Object, default: null },
  progress: { type: Array, default: () => [] },
  state: { type: Object, required: true },
  changes: { type: Array, default: () => [] },
  undo: { type: Object, default: null },
  busy: { type: Boolean, default: false },
});
defineEmits(["primary", "cancel", "undo", "force-apply", "retry-plan", "open-detail"]);

const showChanges = ref(false);
const running = computed(() => !!(props.job && props.job.running));
const titleText = computed(() => {
  if (props.heading) return props.heading;
  if (running.value) {
    const word = props.job && props.job.kind === "repair" ? "自动修复" : "AI 补全";
    return word + (props.stepLabel ? ` · ${props.stepLabel}` : "");
  }
  return props.stepLabel ? `${props.stepLabel} · 下一步` : "下一步";
});
const badge = computed(() => {
  if (running.value) return "进行中";
  if (props.planError) return "判据失败";
  if (props.state && props.state.conflict) return "需确认";
  if (props.state && props.state.error) return "失败";
  if (props.action && props.action.kind === "human") return "需要人工处理";
  if (props.state && props.state.applied) return "已完成";
  if (props.action && props.action.label) return "待处理";
  return "空闲";
});
const resultActive = computed(() => {
  const s = props.state || {};
  return !!(s.applied || s.conflict || s.error || s.hint);
});
const resultTone = computed(() => {
  const s = props.state || {};
  if (s.conflict) return "warn";
  if (s.error) return "error";
  if (s.applied) return "ok";
  return "info";
});
const resultTitle = computed(() => {
  const s = props.state || {};
  if (s.conflict) return String(s.error || "草稿在任务期间已有新改动，结果未自动回填");
  if (s.error) return String(s.error);
  if (s.applied) return String(s.hint || "已通过引擎验收，改动已回填草稿（未保存）");
  return String(s.hint || "");
});
const canPrimary = computed(() => (
  !running.value && props.action && props.action.kind !== "human"
  && !!props.action.label
));
const elapsedText = computed(() => {
  const ms = Number((props.job && props.job.elapsed_ms) || 0);
  if (!ms) return "";
  const sec = Math.round(ms / 1000);
  return sec >= 60 ? `已等待 ${Math.floor(sec / 60)} 分 ${sec % 60} 秒` : `已等待 ${sec} 秒`;
});
//: 阻塞原因压过泛化缺口句：例如缺模型时按钮变成「修改规则」，不能仍说「点 AI 补全」。
const diagnosisText = computed(() => {
  const blocked = props.action && props.action.blockedReason;
  if (blocked) return blocked;
  return props.diagnosis && props.diagnosis.text ? props.diagnosis.text : "";
});
const diagnosisDetail = computed(() => {
  const blocked = props.action && props.action.blockedReason;
  if (blocked) return "";
  return props.diagnosis && props.diagnosis.detail ? String(props.diagnosis.detail) : "";
});
const waitingText = computed(() => (
  props.job && props.job.kind === "repair" ? "自动修复中…" : "准备中…"
));
</script>

<template>
  <div class="sa-card" :class="{ 'is-running': running }">
    <div class="sa-head">
      <span class="sa-title">{{ titleText }}</span>
      <span class="sa-badge">{{ badge }}</span>
      <span class="sa-grow" />
      <span v-if="planLoading && !running" class="sa-meta">重新判断中…</span>
      <el-button v-if="job && job.jobId" link size="small"
                 @click="$emit('open-detail')">明细</el-button>
    </div>

    <template v-if="running">
      <ol class="sa-progress">
        <li v-for="(p, i) in progress" :key="i" :class="'is-' + p.state">
          <span class="sa-dot">{{ p.state === "done" ? "✓" : (p.state === "failed" ? "✕" : "●") }}</span>
          <span>{{ p.label }}<template v-if="p.attempt > 1">（第 {{ p.attempt }} 次）</template></span>
        </li>
        <li v-if="!progress.length" class="is-active">
          <span class="sa-dot">●</span><span>{{ waitingText }}</span>
        </li>
      </ol>
      <div class="sa-foot">
        <span v-if="elapsedText" class="sa-meta">{{ elapsedText }}</span>
        <span class="sa-grow" />
        <el-button size="small" @click="$emit('cancel')">取消</el-button>
      </div>
    </template>

    <template v-else>
      <p v-if="diagnosisText" class="sa-diag"
         :class="{ 'sa-blocked': action && action.blockedReason }">
        {{ diagnosisText }}
      </p>
      <p v-if="diagnosisDetail" class="sa-detail">{{ diagnosisDetail }}</p>
      <p v-if="planError" class="sa-error">
        {{ planError }}
        <el-button link size="small" @click="$emit('retry-plan')">重试</el-button>
      </p>
      <p v-else-if="planLoading && !action && !diagnosisText" class="sa-meta">正在判断下一步…</p>

      <div v-if="resultActive" class="sa-result" :class="'is-' + resultTone">
        <p class="sa-result-title">{{ resultTitle }}</p>
        <div v-if="changes && changes.length" class="sa-changes">
          <button type="button" class="sa-link" @click="showChanges = !showChanges">
            改动 {{ changes.length }} 处
            <span class="sa-chevron" :class="{ 'is-open': showChanges }">▸</span>
          </button>
          <ul v-if="showChanges" class="sa-diff">
            <li v-for="(c, i) in changes" :key="i" :title="c.path">
              <code>{{ c.path }}</code>
              <span class="sa-before">{{ formatChangeValue(c.before) }}</span>
              <span class="sa-arrow">→</span>
              <span class="sa-after">{{ formatChangeValue(c.after) }}</span>
            </li>
          </ul>
        </div>
        <div v-if="(state.applied && undo) || state.conflict" class="sa-result-actions">
          <el-button v-if="state.applied && undo" size="small"
                     @click="$emit('undo')">撤销这次修改</el-button>
          <el-button v-if="state.conflict" size="small" type="warning" plain
                     @click="$emit('force-apply')">仍然应用本次结果</el-button>
        </div>
      </div>

      <div v-if="canPrimary" class="sa-actions">
        <el-button type="primary" size="small"
                   :loading="state.submitting || busy"
                   :disabled="busy"
                   :title="action.title"
                   @click="$emit('primary')">{{ action.label }}</el-button>
        <span v-if="action.usesModel" class="sa-meta">将调用 AI 模型</span>
        <span v-if="action.replaceExisting" class="sa-meta">通过验收后会替换本段旧规则</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.sa-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0 0 10px;
  padding: 10px 12px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  background: var(--app-surface, #fff);
  font-size: 12px;
}
.sa-card.is-running { border-color: var(--el-color-primary-light-5); }
.sa-head { display: flex; align-items: center; gap: 8px; }
.sa-title { font-size: 13px; font-weight: 600; color: var(--el-text-color-primary); }
.sa-badge {
  padding: 0 6px;
  border-radius: 10px;
  background: var(--el-fill-color-light);
  color: var(--el-text-color-secondary);
}
.sa-grow { flex: 1; }
.sa-meta { color: var(--el-text-color-secondary); }
.sa-diag { margin: 0; color: var(--el-text-color-regular); line-height: 1.5; }
.sa-detail {
  margin: 0;
  color: var(--el-text-color-secondary);
  line-height: 1.5;
  word-break: break-word;
}
.sa-error { margin: 0; color: var(--el-color-danger); line-height: 1.5; }
.sa-blocked { color: var(--el-color-warning-dark-2); }
.sa-progress { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.sa-progress li { display: flex; align-items: center; gap: 6px; color: var(--el-text-color-secondary); }
.sa-progress li.is-done { color: var(--el-color-success-dark-2); }
.sa-progress li.is-active { color: var(--el-color-primary); }
.sa-progress li.is-failed { color: var(--el-color-danger); }
.sa-dot { width: 14px; display: inline-block; text-align: center; }
.sa-foot { display: flex; align-items: center; gap: 8px; }
.sa-result {
  padding: 6px 8px;
  border-radius: 4px;
  background: var(--el-fill-color-lighter, #fafafa);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.sa-result.is-ok { background: var(--el-color-success-light-9); }
.sa-result.is-warn { background: var(--el-color-warning-light-9); }
.sa-result.is-error { background: var(--el-color-danger-light-9); }
.sa-result-title { margin: 0; line-height: 1.5; }
.sa-changes { display: flex; flex-direction: column; gap: 4px; }
.sa-link {
  border: none; background: none; padding: 0; cursor: pointer;
  color: var(--el-color-primary); font: inherit; text-align: left;
}
.sa-chevron { display: inline-block; transition: transform 0.15s; }
.sa-chevron.is-open { transform: rotate(90deg); }
.sa-diff { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 3px; }
.sa-diff li { display: flex; gap: 6px; flex-wrap: wrap; word-break: break-all; }
.sa-diff code { color: var(--el-text-color-regular); }
.sa-before { color: var(--el-color-danger); text-decoration: line-through; }
.sa-after { color: var(--el-color-success-dark-2); }
.sa-arrow { color: var(--el-text-color-placeholder); }
.sa-result-actions, .sa-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
</style>
