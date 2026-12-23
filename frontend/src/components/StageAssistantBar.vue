<!-- 步骤操作条：当前步骤的状态、唯一主动作、运行进度与结果都收在同一条里。 -->
<script setup>
import { computed, ref, watch } from "vue";
import { formatChangeValue } from "../utils/assistant";

const props = defineProps({
  stepLabel: { type: String, default: "" },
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
  //: 当前步骤可勾选的 AI 补全字段（`utils/steps.aiFieldOptions` 的产物）
  fieldOptions: { type: Array, default: () => [] },
});
const emit = defineEmits(["primary", "cancel", "undo", "force-apply", "retry-plan", "open-detail"]);

const pickerOpen = ref(false);
const selectedFields = ref([]);
const canPickFields = computed(() => (
  !!props.action && props.action.kind === "ai_assist"
  && props.fieldOptions.length > 0
));
const allSelected = computed(() => (
  props.fieldOptions.length > 0
  && props.fieldOptions.every((f) => selectedFields.value.includes(f.key))
));
const partiallySelected = computed(() => (
  selectedFields.value.length > 0 && !allSelected.value
));
watch(canPickFields, (on) => {
  if (!on) {
    pickerOpen.value = false;
    selectedFields.value = [];
  }
});
watch(() => props.stepLabel, () => {
  pickerOpen.value = false;
  selectedFields.value = [];
});
watch(() => props.state && props.state.jobId, () => {
  pickerOpen.value = false;
  selectedFields.value = [];
});

function toggleAll(checked) {
  selectedFields.value = checked ? props.fieldOptions.map((f) => f.key) : [];
}

function toggleField(field, checked) {
  const next = new Set(selectedFields.value);
  const key = String((field && field.key) || field || "");
  if (key === "webJs") {
    if (checked) {
      next.add("webJs");
      next.add("content");
    } else {
      next.delete("webJs");
    }
  } else if (key === "content") {
    if (checked) {
      next.add("content");
    } else {
      next.delete("content");
      next.delete("webJs");
    }
  } else if (checked) {
    next.add(key);
  } else {
    next.delete(key);
  }
  selectedFields.value = props.fieldOptions
    .map((f) => f.key)
    .filter((k) => next.has(k));
}

function confirmPick() {
  if (!selectedFields.value.length) return;
  const fields = selectedFields.value.slice();
  pickerOpen.value = false;
  selectedFields.value = [];
  emit("primary", { fields });
}

const showChanges = ref(false);
const showDetail = ref(false);
const running = computed(() => !!(props.job && props.job.running));
const titleText = computed(() => {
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
  <section class="sa-bar" :class="{ 'is-running': running }">
    <div class="sa-row">
      <div class="sa-lead">
        <span class="sa-title">{{ titleText }}</span>
        <span class="sa-badge">{{ badge }}</span>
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
        <div class="sa-tools">
          <span v-if="elapsedText" class="sa-meta">{{ elapsedText }}</span>
          <el-button v-if="job && job.jobId" link size="small"
                     @click="$emit('open-detail')">明细</el-button>
          <el-button size="small" @click="$emit('cancel')">取消</el-button>
        </div>
      </template>

      <template v-else>
        <div class="sa-summary">
          <template v-if="planError">
            <span class="sa-error">{{ planError }}</span>
            <el-button link size="small" @click="$emit('retry-plan')">重试</el-button>
          </template>
          <template v-else-if="diagnosisText">
            <span class="sa-diag"
                  :class="{ 'sa-blocked': action && action.blockedReason }">
              {{ diagnosisText }}
            </span>
            <el-button v-if="diagnosisDetail" link size="small"
                       @click="showDetail = !showDetail">
              {{ showDetail ? "收起报错" : "查看报错" }}
            </el-button>
          </template>
          <span v-else-if="planLoading" class="sa-meta">正在判断下一步…</span>
        </div>
        <div class="sa-tools">
          <span v-if="planLoading" class="sa-meta">重新判断中…</span>
          <slot name="secondary" />
          <el-button v-if="job && job.jobId" link size="small"
                     @click="$emit('open-detail')">明细</el-button>
          <el-popover v-if="canPickFields" v-model:visible="pickerOpen"
                      trigger="click" placement="bottom-end" :width="300">
            <template #reference>
              <el-button type="primary" size="small"
                         :loading="state.submitting || busy"
                         :disabled="busy"
                         :title="action.title">{{ action.label }}<span class="sa-caret">▾</span></el-button>
            </template>
            <div class="sa-picker">
              <div class="sa-picker-head">
                <span class="sa-picker-title">选择要补全的字段</span>
                <el-checkbox :model-value="allSelected" :indeterminate="partiallySelected"
                             @change="toggleAll">全选</el-checkbox>
                <span class="sa-grow" />
                <el-button link size="small" @click="pickerOpen = false">取消</el-button>
                <el-button type="primary" size="small" :disabled="!selectedFields.length"
                           @click="confirmPick">补全所选（{{ selectedFields.length }} 项）</el-button>
              </div>
              <div class="sa-picker-fields">
                <div v-for="f in fieldOptions" :key="f.key" class="sa-picker-item">
                  <el-checkbox :model-value="selectedFields.includes(f.key)"
                               @change="(v) => toggleField(f, v)">{{ f.label }}</el-checkbox>
                  <span v-if="f.note" class="sa-meta">{{ f.note }}</span>
                </div>
              </div>
            </div>
          </el-popover>
          <el-button v-else-if="canPrimary" type="primary" size="small"
                     :loading="state.submitting || busy"
                     :disabled="busy"
                     :title="action.title"
                     @click="$emit('primary')">{{ action.label }}</el-button>
        </div>
      </template>
    </div>

    <p v-if="!running && diagnosisDetail && showDetail" class="sa-detail">
      {{ diagnosisDetail }}
    </p>

    <div v-if="!running && resultActive" class="sa-result" :class="'is-' + resultTone">
      <div class="sa-result-row">
        <span class="sa-result-title">{{ resultTitle }}</span>
        <button v-if="changes && changes.length" type="button" class="sa-link"
                @click="showChanges = !showChanges">
          改动 {{ changes.length }} 处
          <span class="sa-chevron" :class="{ 'is-open': showChanges }">▸</span>
        </button>
        <span class="sa-grow" />
        <div v-if="undo || state.conflict" class="sa-result-actions">
          <el-button v-if="undo" size="small"
                     @click="$emit('undo')">撤销这次修改</el-button>
          <el-button v-if="state.conflict" size="small" type="warning" plain
                     @click="$emit('force-apply')">仍然应用本次结果</el-button>
        </div>
      </div>
      <ul v-if="showChanges && changes && changes.length" class="sa-diff">
        <li v-for="(c, i) in changes" :key="i" :title="c.path">
          <code>{{ c.path }}</code>
          <span class="sa-before">{{ formatChangeValue(c.before) }}</span>
          <span class="sa-arrow">→</span>
          <span class="sa-after">{{ formatChangeValue(c.after) }}</span>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.sa-bar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0 0 10px;
  padding: 8px 0;
  border-top: 1px solid var(--el-border-color-lighter, var(--el-border-color-lighter));
  border-bottom: 1px solid var(--el-border-color-lighter, var(--el-border-color-lighter));
  font-size: 12px;
}
.sa-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}
.sa-lead { display: flex; align-items: center; gap: 6px; flex: 0 0 auto; }
.sa-title { font-size: 13px; font-weight: 600; color: var(--el-text-color-primary); }
.sa-badge {
  padding: 0 6px;
  border-radius: 10px;
  background: var(--el-fill-color-light);
  color: var(--el-text-color-secondary);
}
.sa-summary {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1 1 220px;
  min-width: 0;
}
.sa-tools { display: flex; align-items: center; gap: 6px; margin-left: auto; flex-wrap: wrap; }
.sa-grow { flex: 1; }
.sa-meta { color: var(--el-text-color-secondary); }
.sa-diag { color: var(--el-text-color-regular); line-height: 1.5; }
.sa-detail { margin: 0; color: var(--el-text-color-secondary); line-height: 1.5; word-break: break-word; }
.sa-error { color: var(--el-color-danger); line-height: 1.5; }
.sa-blocked { color: var(--el-color-warning-dark-2); }
.sa-progress {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: row;
  flex-wrap: wrap;
  gap: 4px 10px;
  flex: 1 1 220px;
  min-width: 0;
}
.sa-progress li { display: inline-flex; align-items: center; gap: 4px; color: var(--el-text-color-secondary); }
.sa-progress li.is-done { color: var(--el-color-success-dark-2); }
.sa-progress li.is-active { color: var(--el-color-primary); }
.sa-progress li.is-failed { color: var(--el-color-danger); }
.sa-dot { width: 12px; display: inline-block; text-align: center; }
.sa-result {
  padding: 6px 8px;
  border-radius: 4px;
  background: var(--el-fill-color-lighter, #fafafa);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.sa-result.is-ok { background: var(--el-color-success-light-9); }
.sa-result.is-warn { background: var(--el-color-warning-light-9); }
.sa-result.is-error { background: var(--el-color-danger-light-9); }
.sa-result-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sa-result-title { line-height: 1.5; }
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
.sa-result-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.sa-caret { margin-left: 4px; font-size: 10px; opacity: 0.85; }
.sa-picker { display: flex; flex-direction: column; gap: 6px; font-size: 12px; }
.sa-picker-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sa-picker-title { font-weight: 600; color: var(--el-text-color-primary); }
.sa-picker-fields { display: flex; align-items: center; gap: 4px 14px; flex-wrap: wrap; }
.sa-picker-item { display: inline-flex; align-items: center; gap: 4px; }
</style>
