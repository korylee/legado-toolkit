<!--
  AI 补全明细的主体：身份一行、结论概况、逐字段终态 + 证据 + 一个动作、模型调用账。
  由任务明细弹窗（TaskDetailDialog）在 kind=stage_assistant 时挂。

  状态从**这条任务自己的观测帧**算（取词与四态判据在 `utils/agentRun`，唯一一份），
  不走 `useAgentRun` 单例：那一份是「当前这一轮」，它的职责是落输入框——而弹窗能打开
  任何一条历史补全，读单例会把正在跑的那一轮显示成历史那一轮（两侧各取一半时，
  分歧落在不报错的一侧）。
-->
<script setup>
import { computed, ref, watch } from "vue";

import { jobLlmCallDetail, jobLlmCalls } from "../api/rules";
import { useJobs } from "../composables/useJobs";
import {
  agentBudgetNotes,
  agentEventLine,
  fieldLabelOf,
  mergeResultRows,
} from "../utils/agentRun";
import { STEP_LABELS } from "../utils/steps";

const props = defineProps({
  jobId: { type: String, default: "" },
  //: 详情投影：结果体是事件到齐前的兜底（同 useAgentRun 的那条判据）
  detail: { type: Object, default: null },
});

const { frameOf } = useJobs();

const frame = computed(() => (props.jobId ? frameOf(props.jobId) : null) || null);
const aiEvents = computed(() =>
  ((frame.value && frame.value.events) || []).filter((ev) =>
    ["ai_call", "candidate"].includes(String((ev && ev.entity) || "")),
  ),
);
const started = computed(
  () => aiEvents.value.find((ev) => ev.entity === "ai_call" && ev.to === "running") || null,
);
const stepLabel = computed(() => {
  const code =
    (started.value && started.value.stage) ||
    (props.detail && props.detail.result
      && (props.detail.result.stage || props.detail.result.step)) ||
    "";
  return STEP_LABELS[code] || code;
});
const doneEvent = computed(
  () => aiEvents.value.find((ev) => ev.entity === "ai_call" && ev.to === "done") || null,
);
const summary = computed(() =>
  doneEvent.value ? agentEventLine(doneEvent.value).text : "",
);
//: 预算触顶那几句是结果体的事实（`ai_done.stop` 与 `budget` 同源），流里没有第二份
const notes = computed(() => agentBudgetNotes(props.detail && props.detail.result));

const rows = computed(() => {
  const startedFields = (started.value && started.value.data && started.value.data.fields) || [];
  const result = props.detail && props.detail.result;
  const fields = startedFields.length ? startedFields
    : ((result && result.fields) || []).map((f) => String(f.field || "")).filter(Boolean);
  return mergeResultRows(aiEvents.value, result, fields);
});
const result = computed(() => (props.detail && props.detail.result) || null);
const filledCount = computed(() => rows.value.filter((r) => r.rule).length);
const failedCount = computed(() => rows.value.filter((r) => !r.rule && (r.observed || r.error)).length);
const deterministic = computed(() => ((result.value && result.value.fields) || [])
  .some((f) => String((f && f.why) || "").includes("确定性生成")));
const contentOutcome = computed(() => (result.value && result.value.content_outcome) || null);
const outcomeLabel = computed(() => {
  const s = String((contentOutcome.value && contentOutcome.value.status) || "");
  return ({ usable: "可用", unverifiable: "无法判定", failed: "验不过", absent: "没有可验内容" })[s] || s;
});
const outcomeTone = computed(() => {
  const s = String((contentOutcome.value && contentOutcome.value.status) || "");
  return s === "usable" ? "success" : (s === "unverifiable" ? "warning" : "danger");
});
const requiredHeaderText = computed(() => {
  const h = (contentOutcome.value && contentOutcome.value.required_header) || {};
  return Object.entries(h).map(([k, v]) => k + "=" + v).join("；");
});
const expanded = ref([]);
function triedOf(row) { return Array.isArray(row && row.tried) ? row.tried : []; }
function isExpanded(field) { return expanded.value.includes(field); }
function toggleEvidence(field) {
  expanded.value = isExpanded(field)
    ? expanded.value.filter((f) => f !== field)
    : [...expanded.value, field];
}

// —— 模型调用账：折叠块展开才取（提示词全文几十 KB，按需单取）——
const ledgerOpen = ref(false);
const calls = ref([]);
const callsError = ref("");
const openSeq = ref(0);
const callDetail = ref(null);

async function loadCalls() {
  callsError.value = "";
  if (!props.jobId) {
    calls.value = [];
    return;
  }
  try {
    const out = await jobLlmCalls(props.jobId);
    calls.value = (out && out.items) || [];
  } catch (e) {
    // 账本是排障材料：读不到就说读不到，不拦明细、也不假装没有
    calls.value = [];
    callsError.value = "模型调用账读取失败：" + String((e && e.message) || e);
  }
}
watch(ledgerOpen, (open) => {
  if (open) void loadCalls();
});

async function openCall(seq) {
  if (openSeq.value === seq) {
    openSeq.value = 0;
    callDetail.value = null;
    return;
  }
  openSeq.value = seq;
  callDetail.value = null;
  try {
    const got = await jobLlmCallDetail(props.jobId, seq);
    if (openSeq.value !== seq) return;      // 期间点了别的调用/收起：别覆盖
    callDetail.value = got;
  } catch (e) {
    if (openSeq.value !== seq) return;
    callDetail.value = { error: String((e && e.message) || e) };
  }
}
</script>

<template>
  <div class="arp">
    <!-- 身份一行：哪一步、补几个字段（`ai_started` 的真事实；字段清单还没到时不摆数量） -->
    <div class="arp-mat">
      <span class="arp-k">{{ stepLabel ? stepLabel + " 步" : "AI 补全" }}</span>
      <template v-if="rows.length">
        <span class="arp-sep">·</span><span>{{ rows.length }} 个字段</span>
      </template>
    </div>

    <p v-if="summary" class="arp-summary">{{ summary }}</p>
    <div v-for="(n, i) in notes" :key="'note' + i" class="arp-note muted">{{ n }}</div>
    <div v-if="contentOutcome" class="arp-outcome">
      <el-tag size="small" :type="outcomeTone" effect="plain">{{ outcomeLabel }}</el-tag>
      <span class="arp-reason">{{ contentOutcome.why }}</span>
      <div v-if="requiredHeaderText" class="muted arp-line">需要请求头：{{ requiredHeaderText }}</div>
    </div>
    <p v-if="!contentOutcome && rows.length" class="arp-summary">
      已补 {{ filledCount }} 个字段<template v-if="failedCount">；{{ failedCount }} 个没补上（原因见下）</template>
    </p>

    <!-- 逐字段：规则 / 原因（证据可展开）；不再有终态标签与逐行动作 -->
    <table v-if="rows.length && !contentOutcome" class="arp-table">
      <thead>
        <tr><th>字段</th><th>规则 / 原因（可展开证据）</th></tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.field">
          <td class="arp-name">
            {{ row.label }}
            <code v-if="row.state" class="arp-state">{{ row.state }}</code>
          </td>
          <td>
            <span v-if="row.rule" class="arp-rule" :title="row.rule">{{ row.rule }}</span>
            <span v-else-if="row.observed || row.error" class="arp-reason"
                  :title="row.observed || row.error">{{ row.observed || row.error }}</span>
            <span v-if="row.count" class="muted arp-count">· 取到 {{ row.count }} 条</span>
            <template v-if="triedOf(row).length">
              <button type="button" class="arp-fold-toggle" @click="toggleEvidence(row.field)">
                试过 {{ triedOf(row).length }} 条
                <span class="arp-chevron" :class="{ 'is-open': isExpanded(row.field) }">▸</span>
              </button>
              <div v-if="isExpanded(row.field)" class="arp-evidence">
                <div v-for="(t, ti) in triedOf(row)" :key="'t' + ti" class="arp-tried">
                  <code>{{ t.rule }}</code>
                  <span :class="t.ok ? 'muted' : 'arp-reason'">
                    {{ t.ok ? "取到 " + (t.count || 0) + " 条" : (t.error || "无结果") }}
                  </span>
                </div>
              </div>
            </template>
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="ledgerOpen && callsError" class="arp-reason">{{ callsError }}</div>
    <div class="arp-fold">
      <button type="button" class="arp-fold-toggle" :aria-expanded="ledgerOpen"
              @click="ledgerOpen = !ledgerOpen">
        模型调用账<span class="arp-chevron" :class="{ 'is-open': ledgerOpen }">▸</span>
      </button>
      <template v-if="ledgerOpen">
        <div v-if="!calls.length && !callsError" class="muted arp-line">
          {{ deterministic ? "这一轮由确定性规则生成，没有调用模型。" : "这一轮没有调用模型。" }}
        </div>
        <div v-for="call in calls" :key="call.seq" class="arp-call">
          <button type="button" class="arp-fold-toggle" @click="openCall(call.seq)">
            #{{ call.seq }} {{ call.kind }} ·
            {{ (call.fields || []).map(fieldLabelOf).join("、") || "—" }}
            <span class="arp-chevron" :class="{ 'is-open': openSeq === call.seq }">▸</span>
          </button>
          <span class="muted arp-line">
            {{ call.model || "" }}
            <template v-if="call.usage && call.usage.prompt_tokens">
              · 输入 {{ call.usage.prompt_tokens }} / 输出
              {{ call.usage.completion_tokens || 0 }} tokens
            </template>
            · 提示词 {{ call.prompt_chars }} 字符
          </span>
          <p v-if="call.error" class="arp-reason">{{ call.error }}</p>
          <div v-if="openSeq === call.seq" class="arp-call-detail">
            <p v-if="!callDetail" class="muted arp-line">正在取全文…</p>
            <p v-else-if="callDetail.error" class="arp-reason">{{ callDetail.error }}</p>
            <template v-else>
              <div class="muted arp-line">发出去的提示词</div>
              <pre class="arp-raw">{{ callDetail.prompt }}</pre>
              <div class="muted arp-line">模型原样输出</div>
              <pre class="arp-raw">{{ callDetail.response }}</pre>
            </template>
          </div>
        </div>
      </template>
    </div>


  </div>
</template>

<style>
/* 本件渲染在 el-dialog 里：teleport 到 body，scoped 够不到（AGENTS #15），
   整个样式块不带 scoped、用 .arp 前缀限定。 */
.arp { display: flex; flex-direction: column; gap: 8px; font-size: 13px; }
.arp-mat {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 7px 10px; font-size: 12px; color: var(--el-text-color-secondary);
  background: var(--el-fill-color-light); border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
}
.arp-mat .arp-k { color: var(--el-text-color-regular); }
.arp-summary { margin: 0; font-size: 12px; color: var(--el-text-color-secondary); }
.arp-note { font-size: 12px; }
.arp-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.arp-table th, .arp-table td {
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  padding: 3px 6px; text-align: left; vertical-align: top; word-break: break-all;
}
.arp-table th { background: var(--el-fill-color-lighter, #fafafa); font-weight: 500; }
.arp-name { white-space: nowrap; font-weight: 500; }
.arp-rule { font-family: Consolas, Monaco, monospace; }
.arp-state { margin-left: 6px; padding: 0 4px; font-family: Consolas, Monaco, monospace;
  font-size: 12px; color: var(--el-text-color-secondary); }
.arp-reason { color: var(--el-color-danger); }
.arp-count { font-size: 12px; white-space: nowrap; }
.arp-fold { margin-top: 4px; font-size: 12px; }
.arp-fold-toggle {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 6px; margin-left: -6px;
  border: none; border-radius: 4px; background: none;
  color: var(--el-color-primary); font: inherit; cursor: pointer;
}
.arp-fold-toggle:hover { background: var(--el-fill-color-light); }
.arp-chevron { transition: transform 0.15s; }
.arp-chevron.is-open { transform: rotate(90deg); }
.arp-line { margin: 4px 0; font-size: 12px; }
.arp-call { margin: 6px 0; font-size: 12px; }
.arp-call-detail { margin-top: 4px; }
.arp-raw {
  max-height: 260px; overflow: auto; margin: 0; padding: 10px;
  background: var(--el-fill-color-light); border-radius: 4px;
  white-space: pre-wrap; font-size: 12px;
}
.arp-actions { margin-top: 4px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.arp-outcome { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 6px 0; }
.arp-evidence { margin: 4px 0 0; padding-left: 4px; font-size: 12px; }
.arp-tried { display: flex; gap: 6px; align-items: baseline; margin: 2px 0; word-break: break-all; }
.arp-tried code { font-family: Consolas, Monaco, monospace; }
</style>
