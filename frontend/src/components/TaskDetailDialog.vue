<script setup>
// 任务明细弹窗：**所有 kind 共用的唯一明细**——同一个弹窗承担两种时序，在跑时是进度，
// 结束后是结果明细。
//
// 为什么合成一个而不是两个：这两件事看的是同一条任务的同一段生命周期，分开做必然
// 出现「进度弹窗说 100%、明细弹窗说还在跑」这类矛盾；而且两个组件要各写一份轮询。
// 打开时先拉一次详情，状态走那条共享观测流（每个任务一条，终态即停）。
//
// **一副骨架，body 按 kind 分叉**（差别只在取词层）：
//   校验    通过/未通过胶囊 + 状态变化清单 + 时间线 + 百分比进度
//   调试    身份行 + 步骤条（`detail.steps`，后端从事件现算，在跑与终态同一份）+ 时间线
//   AI 生成 四段进度 + 结论一句（后端原话）+ 每段规则表 + 时间线
//   AI 补全 逐字段四态与模型调用账（`AgentRunPanel` 自己从观测帧取数）
// 时间线只给原文，判定归步骤条/胶囊——同一个事实不在两处各说一遍（AGENTS #10）。
//
// 进度只报后端给的真实数（不做估算/ETA）；「正在校验某源」这类瞬时状态引擎没上报，不编。
import { ref, computed, watch, onUnmounted } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  deleteJob as deleteJobApi,
  getJobDetail,
  retryJob as retryJobApi,
} from "../api/jobs";
import { healthLabel } from "../utils/health";
import {
  isWorseHealth,
  jobCanCancel,
  jobDetailTitle,
  jobIsInFlight,
  jobIsTerminal,
  jobStatusType,
} from "../utils/jobs";
import { displayJobPhase, jobStatusText } from "../utils/statusCatalog.js";
import { STEP_LABELS } from "../utils/steps.js";
import { useJobs } from "../composables/useJobs";
import { healthNeedsAction } from "../utils/tags";
import { cancelJobWithConfirm } from "../composables/useJobCancel";
import { stripItems } from "../utils/stepStrip";
import {
  generateConclusion,
  generateImageNote,
  generateRuleRows,
  generateUnrun,
} from "../utils/generateResult";
import StepStrip from "./StepStrip.vue";
import AgentRunPanel from "./AgentRunPanel.vue";
import JobTimeline from "./JobTimeline.vue";
import TaskProgress from "./TaskProgress.vue";

const emit = defineEmits(["changed"]);

const visible = ref(false);
const jobId = ref("");
function open(id) {
  if (!id) return;
  jobId.value = String(id);
  visible.value = true;
}

function close() {
  visible.value = false;
  jobId.value = "";
}

defineExpose({ open, close });

const { watchJob, frameOf, jobById } = useJobs();

const detail = ref(null);
// 一键生成的段名清单（详情接口的 `stages`）。其它任务为空。
const stageNames = computed(() => (detail.value && detail.value.stages) || []);
//: 跑完的段结论（`result.stages`）：进度卡片据此上色，不信 `progress`
//: （它表示「正在跑第几段」，跑完不会等于段数）。
const finalStages = computed(() => {
  const r = (detail.value && detail.value.result) || {};
  return r.stages || [];
});
const detailLoading = ref(false);
const rawOpen = ref(false);

//: 详情给静态字段，流里的任务行只覆盖**会变的**那几个。整体展开会把详情里的富字段
//: 盖成轻量版（比如 summary 丢掉 changed_items）——那是两个投影，不能直接叠。
const job = computed(() => {
  const d = detail.value || {};
  const l = (frameOf(jobId.value) || {}).job || jobById(jobId.value) || {};
  return {
    ...d,
    status: l.status || d.status,
    phase: l.phase || d.phase,
    progress: l.progress ?? d.progress,
    total: l.total ?? d.total,
    // 进度语义与两个耗时：`TaskProgress` 要用（百分比 vs 第 N/M 段、本段已用）
    progress_kind: l.progress_kind || d.progress_kind,
    elapsed_ms: l.elapsed_ms ?? d.elapsed_ms,
    phase_ms: l.phase_ms ?? d.phase_ms,
    kind: l.kind || d.kind,
    updated_at: l.updated_at || d.updated_at,
  };
});
const summary = computed(() => (detail.value || {}).summary || null);
const inFlight = computed(() => jobIsInFlight(job.value.status));
const kind = computed(() => String(job.value.kind || ""));
const isDebug = computed(() => kind.value === "jvm_debug");
const isAgent = computed(() => kind.value === "agent_loop");
const isGenerate = computed(() => kind.value === "generate_source");
const isRegenerate = computed(() => kind.value === "regenerate_stage");
//: 有没有**自带的 body**（骨架之外它总有可看的东西）。没有的 kind（导入、连通性检查这类）
//: 才轮到说「没有可展示的结果」——判据按 kind，不按「有没有 summary」：调试跑完
//: 没有 summary，照旧判据会在结果正上方说这句自相矛盾的话。
const hasOwnBody = computed(() =>
  ["jvm_run", "check", "jvm_debug", "agent_loop", "generate_source",
   "regenerate_stage"].includes(kind.value),
);
const title = computed(() => {
  if (isRegenerate.value) {
    const word = STEP_LABELS[String(job.value.phase || "")];
    return "AI 补全" + (word || "段落") + (inFlight.value ? "进行中" : "明细");
  }
  return jobDetailTitle(kind.value, inFlight.value);
});

// —— 调试：身份行 + 步骤条 ——
//: 起跑条件的取词（消费侧，后端只给码——AGENTS #24④）。`debug_input.target` 的取值域
//: 是提交侧那份 `STEP_TARGETS`/"search"/"custom_key"。
//: **`custom_key` 不在这里**：它不是某一段，而是「直接给了一个调试 key」——
//: 硬翻译成「从X开始调试」必然含糊（说清是什么段就得编一个不存在的段名）。
//: 它那一格的原文（`query`，就是 key 本身）已经露在身份行上了，读者自己看得出是哪一段。
const TARGET_WORDS = {
  search: "从搜索开始调试",
  explore: "从发现开始调试",
  info: "从详情开始调试",
  toc: "从目录开始调试",
  content: "从正文开始调试",
};
const debugInput = computed(() => (detail.value || {}).debug_input || null);
const debugIdentity = computed(() => {
  if (!isDebug.value) return [];
  const parts = ["本机引擎"];
  const d = debugInput.value || {};
  if (d.available) {
    // `custom_key` 走这一支：这一跑没有「段」的概念，摆的就是 key 原文（后端把 target
    // 改写成 custom_key、query 换成 key，见 `backend/api/jobs._debug_run_input`）。
    // 其余档摆段名起点，`query` 是搜的那个关键词，单独列。
    if (d.target === "custom_key") {
      if (d.query) parts.push(`调试 key：${d.query}`);
    } else {
      const word = TARGET_WORDS[d.target] || "";
      if (word) parts.push(word);
      if (d.query) parts.push(`关键词「${d.query}」`);
    }
    // 只在**真的走了代理**时挂标签：没走就不显示（配了策略不等于这次用了）
    if (d.proxy) parts.push("系统代理");
  }
  const src = String((detail.value || {}).source_url_raw || "");
  if (src) parts.push(src);
  return parts;
});
const debugSteps = computed(() =>
  stripItems({ steps: (detail.value || {}).steps || [] }),
);

// —— AI 生成：结论一句 + 每段规则表 ——
const genConclusion = computed(() =>
  generateConclusion((detail.value || {}).result),
);
const genUnrun = computed(() =>
  generateUnrun((detail.value || {}).result, stageNames.value),
);
const genRows = computed(() =>
  generateRuleRows((detail.value || {}).result),
);
const genImageNote = computed(() =>
  generateImageNote((detail.value || {}).result),
);

// —— AI 补全整段模式（regenerate_stage）：单段结论 + 字段规则表 ——
const regenResult = computed(() => (detail.value && detail.value.result) || null);
const regenRows = computed(() => {
  const r = regenResult.value;
  if (!r) return [];
  return (r.fields || [])
    .filter((f) => f && f.rule)
    .map((f) => ({
      key: String(f.field || ""),
      rule: String(f.rule),
      state: String(f.state || ""),
    }));
});
const regenConclusion = computed(() => {
  const r = regenResult.value;
  if (!r) return "";
  const stage = STEP_LABELS[String(r.stage || "")] || String(r.stage || "");
  if (r.ok) return (stage ? `AI 补全${stage}` : "AI 补全") + "完成并已通过引擎验收";
  return `AI 补全未通过：${String(r.reason || "原因未记录")}`;
});

// —— 校验：变化清单里变坏的排最前 ——
//: 结果态真正的入口是「哪些源坏了」，不是「有几条变化」——顺序本身就是权重。
//: 哪档算坏由后端下发，见 isWorseHealth。
const changedItems = computed(() => {
  const items = (summary.value && summary.value.changed_items) || [];
  return [...items].sort(
    (a, b) =>
      Number(isWorseHealth(b.to, healthNeedsAction.value)) -
      Number(isWorseHealth(a.to, healthNeedsAction.value)),
  );
});

async function loadDetail() {
  const id = jobId.value;
  if (!id) return;
  detailLoading.value = true;
  try {
    const data = await getJobDetail(id);
    if (id === jobId.value) detail.value = data;
  } catch (e) {
    ElMessage.error("加载任务结果失败：" + e.message);
  } finally {
    detailLoading.value = false;
  }
}

let stopWatch = null;

watch(
  () => [visible.value, jobId.value],
  ([isOpen, id]) => {
    if (stopWatch) {
      stopWatch();
      stopWatch = null;
    }
    detail.value = null;
    rawOpen.value = false;
    if (!isOpen || !id) return;
    // 状态走那一条流（每个任务一条，与时间线共用）
    stopWatch = watchJob(id, async () => {
      await loadDetail(); // 终态：结果这一次才写得全
    });
    void loadDetail();
  },
  { immediate: true },
);

onUnmounted(() => {
  if (stopWatch) stopWatch();
});

async function cancelJob() {
  if (await cancelJobWithConfirm(jobId.value, kind.value)) emit("changed");
}

async function retryJob() {
  const again = job.value.status === "done";
  try {
    await ElMessageBox.confirm(
      again
        ? "将使用相同参数再运行一次，原任务会保留。"
        : "将使用相同参数重新提交，原任务会保留。",
      again ? "再次运行" : "重试任务",
      {
        type: "warning",
        confirmButtonText: again ? "再次运行" : "重试",
        cancelButtonText: "返回",
      },
    );
    const created = await retryJobApi(jobId.value);
    ElMessage.success("已创建新任务");
    close();
    emit("changed", created.job_id || "");
  } catch (e) {
    if (e !== "cancel" && e !== "close")
      ElMessage.error("提交重试失败：" + e.message);
  }
}

async function deleteJob() {
  try {
    await ElMessageBox.confirm(
      "删除后将移除任务记录和结果，不能恢复。",
      "删除任务",
      {
        type: "warning",
        confirmButtonText: "删除",
        cancelButtonText: "返回",
      },
    );
    await deleteJobApi(jobId.value);
    ElMessage.success("任务已删除");
    close();
    emit("changed", "");
  } catch (e) {
    if (e !== "cancel" && e !== "close")
      ElMessage.error("删除任务失败：" + e.message);
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="title"
    width="min(880px, 92vw)"
    top="6vh"
    append-to-body
    class="task-detail-dialog"
    modal-class="task-detail-overlay"
    :close-on-click-modal="false"
  >
    <div v-loading="detailLoading" class="td-body">
      <div class="td-head">
        <el-tag size="small" :type="jobStatusType(job.status)">
          {{ jobStatusText(job.status) }}
        </el-tag>
        <!-- 在跑时给阶段配一个呼吸点：文字说「编译中」，可一屏灰看不出它还活着 -->
        <span v-if="inFlight" class="td-pulse" />
        <span class="muted">{{ displayJobPhase(job) }}</span>
        <span v-if="job.retry_of" class="muted"
          >· 由 {{ job.retry_of }} 重试而来</span
        >
        <span class="grow" />
        <!-- 任务号是标识、不是技术细节：报障时要把它交出去，放在头上一行里 -->
        <span v-if="jobId" class="muted td-jid" :title="jobId">{{
          jobId
        }}</span>
        <el-button
          v-if="inFlight && jobCanCancel(job.kind)"
          size="small"
          type="warning"
          plain
          @click="cancelJob"
        >
          取消任务
        </el-button>
      </div>

      <!-- 身份行（调试）：这次跑的是哪个源、什么条件。源地址长，省略号让位、title 给全文 -->
      <div v-if="isDebug && debugIdentity.length" class="td-mat">
        <template v-for="(p, i) in debugIdentity" :key="'id' + i">
          <span v-if="i > 0" class="td-sep">·</span>
          <span class="td-src" :title="p">{{ p }}</span>
        </template>
      </div>

      <!-- 进度区。两条 lane 各走各的：
           调试的「进度」是步骤条——四步串行、每步耗时差几十倍，百分比是假的，
           而 `TaskProgress` 的 step 分支要 `progress_kind="step"` + `stages`，
           这两个只有生成给；补全/校验与生成维持 `TaskProgress`。 -->
      <StepStrip v-if="isDebug && debugSteps.length" :items="debugSteps" class="td-steps" />
      <TaskProgress v-else-if="!isAgent && !isRegenerate" :job="job" :stages="stageNames"
                    :final-stages="finalStages" />

      <!-- AI 生成：结论一句（后端原话，AGENTS #4）与没跑到的段；规则表在 body 里 -->
      <template v-if="isGenerate && !inFlight">
        <p v-if="genConclusion" class="td-concl">{{ genConclusion }}</p>
        <p v-if="genUnrun" class="muted td-unrun">没跑到的段：{{ genUnrun }}</p>
        <p v-if="genImageNote" class="muted td-unrun">{{ genImageNote }}</p>
      </template>

      <template v-if="summary">
        <div class="td-summary">
          <span class="chip"
            >通过 <b>{{ summary.ok }}</b></span
          >
          <span class="chip"
            >未通过
            <b :class="{ bad: summary.fail > 0 }">{{ summary.fail }}</b></span
          >
          <span v-if="summary.changed_total" class="chip">
            相对上次变化 <b>{{ summary.changed_total }}</b> 条
          </span>
          <span v-else class="muted">相对上次无变化</span>
        </div>
        <div
          v-for="(w, i) in summary.warnings"
          :key="'warn' + i"
          class="td-warn"
        >
          {{ w }}
        </div>
        <div v-if="changedItems.length" class="td-changes">
          <div class="muted td-section-title">
            状态变化（{{ summary.changed_items.length }} /
            {{ summary.changed_total }} 条）
          </div>
          <div
            v-for="(c, i) in changedItems"
            :key="'item' + i"
            class="td-change"
            :class="{
              'is-worse': isWorseHealth(c.to, healthNeedsAction.value),
            }"
          >
            <span class="td-name" :title="c.name">{{
              c.name || "（无名）"
            }}</span>
            <span class="muted td-url" :title="c.url">{{ c.url }}</span>
            <span class="muted">{{ healthLabel(c.from) }} → </span>
            <span :class="'to-' + c.to">{{ healthLabel(c.to) }}</span>
          </div>
        </div>
      </template>

      <div v-if="detail?.skipped_rule_incomplete" class="td-warn">
        已跳过
        {{ detail.skipped_rule_incomplete }} 条规则不完整的源，未执行校验。
      </div>
      <div v-if="job.error" class="td-warn">
        {{ job.error }}
      </div>
      <!-- 回退原因不是「技术细节」：它说明这次为什么没走常驻引擎、为什么慢，
           有值就该露出来，不该等人去展开一个折叠块 -->
      <div v-if="detail && detail.daemon_fallback_reason" class="td-warn">
        {{ detail.daemon_fallback_reason }}
      </div>

      <!-- AI 补全：逐字段四态就是这条任务的过程与结果，取数在件内（观测帧 + 结果体兜底） -->
      <AgentRunPanel v-if="isAgent" :job-id="jobId" :detail="detail" />

      <!-- AI 生成的交付物：每段落的规则（结果体到了才有；取消/中断时可能只有前几段） -->
      <table v-if="genRows.length" class="td-rule-table">
        <thead>
          <tr><th>段</th><th>字段</th><th>规则</th></tr>
        </thead>
        <tbody>
          <tr v-for="(r, i) in genRows" :key="'rule' + i">
            <td class="td-rule-step">{{ r.step }}</td>
            <td>{{ r.key }}</td>
            <td class="td-rule-src"><code>{{ r.rule }}</code></td>
          </tr>
        </tbody>
      </table>

      <!-- AI 补全整段模式：单段结论与通过验收的规则表 -->
      <template v-if="isRegenerate && regenResult">
        <p class="td-concl">{{ regenConclusion }}</p>
        <table v-if="regenRows.length" class="td-rule-table">
          <thead>
            <tr><th>字段</th><th>规则</th></tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in regenRows" :key="'regen' + i">
              <td>{{ r.key }}</td>
              <td class="td-rule-src"><code>{{ r.rule }}</code></td>
            </tr>
          </tbody>
        </table>
      </template>

      <!-- 有事件账本的 kind 都挂时间线（jvm_run / jvm_debug / generate_source / regenerate_stage）：
           `/api/jobs/{id}/timeline` 同一帧。执行方式是时间线头部那颗胶囊：
           它决定这次会不会慢，与逐块明细是同一件事。`job-kind` 让取词按 lane 分派
           （调试那条线是引擎原文，不另摆时间戳列）。AI 补全的线在 `AgentRunPanel` 里。 -->
      <JobTimeline
        v-if="['jvm_run', 'jvm_debug', 'generate_source', 'regenerate_stage'].includes(kind)"
        :job-id="jobId"
        :job-kind="kind"
        :status="job.status"
        :execution-mode="detail?.execution_mode || ''"
        :execution-note="detail?.execution_note || ''"
        :chunk-reports="detail?.chunk_reports || []"
      />

      <div v-if="!hasOwnBody && !summary && !job.error && !inFlight"
           class="muted td-empty">
        这次任务没有可展示的结果。
      </div>

      <!-- 原始结果：生成/导入类任务要核对返回值时才有用，默认收起 -->
      <div v-if="detail && detail.result != null" class="td-fold">
        <button
          type="button"
          class="td-fold-toggle"
          :aria-expanded="rawOpen"
          @click="rawOpen = !rawOpen"
        >
          原始结果<span class="td-fold-chevron" :class="{ 'is-open': rawOpen }"
            >▸</span
          >
        </button>
        <pre v-if="rawOpen" class="td-raw">{{
          JSON.stringify(detail.result, null, 2)
        }}</pre>
      </div>
    </div>

    <template #footer>
      <el-button
        v-if="jobIsTerminal(job.status)"
        type="danger"
        plain
        @click="deleteJob"
      >
        删除
      </el-button>
      <!-- AI 补全没有「再次运行」：同参数重放等于再烧一次预算。它该在 `AgentRunPanel`
           里按终态给「带原因再试 / 重新验收」——动作必须换输入，不是重放。 -->
      <el-button
        v-if="jobIsTerminal(job.status) && kind !== 'agent_loop'"
        @click="retryJob"
      >
        {{ job.status === "done" ? "再次运行" : "重试" }}
      </el-button>
      <el-button type="primary" @click="close">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>/* 弹窗骨架的下一层（上一层在文件末尾的无 scoped 块）：内容区自己也是 flex
   容器，才能把剩余高度交给时间线。`flex: 1 0 auto` 的 shrink=0 是刻意的——
   结果态内容超长时不许缩，让它撑出外层的滚动条；有富余时才撑满（进行中态）。 */.td-body {
  flex: 1 0 auto;
  min-height: 80px;
  display: flex;
  flex-direction: column;
}/* 除时间线外都不参与伸缩：flex 的默认 shrink=1，漏了这条会把结果态的结论
   胶囊与变化清单一起压扁——不报错，只是看着不对。 */.td-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}.td-head .grow {
  flex: 1 1 auto;
}/* 身份行：调试那一行条件（起跑 · 关键词 · 缓存 · 源地址） */.td-mat {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding: 7px 10px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color-light);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
}.td-mat .td-sep {
  color: var(--el-border-color);
}.td-mat .td-src {
  max-width: 46ch;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}/* 步骤条（调试）：与工作台共用 `StepStrip`，圆点与芯片的口径必然一致 */.td-steps {
  margin-top: 10px;
}.td-jid {
  font-family: Consolas, Monaco, monospace;
  font-size: 12px;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  user-select: all;
}/* 一屏灰的进度里唯一的动静：它在动，就说明引擎还活着 */.td-pulse {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--el-color-primary);
  animation: td-pulse 1.4s ease-in-out infinite;
}@keyframes td-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.25;
  }
}/* AI 生成的结论一句：停在什么是后端原话，值得比灰字重一档 */.td-concl {
  margin: 10px 0 0;
  font-size: 13px;
  font-weight: 600;
  word-break: break-all;
}.td-unrun {
  margin: 4px 0 0;
  font-size: 12px;
}/* 每段规则表：与补全的逐字段表同款三列薄线 */.td-rule-table {
  width: 100%;
  margin-top: 10px;
  border-collapse: collapse;
  font-size: 12px;
}.td-rule-table th,
.td-rule-table td {
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  padding: 3px 6px;
  text-align: left;
  vertical-align: top;
  word-break: break-all;
}.td-rule-table th {
  background: var(--el-fill-color-lighter, #fafafa);
  font-weight: 500;
}.td-rule-step {
  white-space: nowrap;
}.td-rule-src code {
  font-family: Consolas, Monaco, monospace;
}/* 结论统计是全局 `.chip` 胶囊（任务抽屉、执行方式、统计条筛选都用同一个） */.td-summary {
  display: flex;
  gap: var(--app-space-2);
  flex-wrap: wrap;
  margin-top: var(--app-space-3);
}/* 错误与告警从裸红字升级成警示容器：读得出来「这是一条消息」而不是普通文本 */.td-warn {
  margin-top: 10px;
  padding: 8px 12px;
  line-height: 1.6;
  font-size: 13px;
  color: var(--el-color-danger);
  word-break: break-all;
  background: var(--el-color-danger-light-9, #fef0f0);
  border: 1px solid var(--el-color-danger-light-7, #fde2e2);
  border-radius: var(--app-radius-md);
}.td-section-title {
  margin: 14px 0 6px;
  font-size: 12px;
}.td-changes {
  max-height: 40vh;
  overflow-y: auto;
  margin-top: 4px;
}.td-change {
  display: flex;
  gap: 7px;
  align-items: baseline;
  line-height: 1.8;
  font-size: 12px;
  /* 透明边占位：恶化行加红边时整行不会右移 */
  padding-left: 8px;
  border-left: 2px solid transparent;
}.td-change + .td-change {
  border-top: 1px solid var(--el-border-color-extra-light);
}/* 变坏的先看：结果态真正的入口是「哪些源坏了」，不是「有几条变化」 */.td-change.is-worse {
  border-left-color: var(--el-color-danger);
  background: var(--el-color-danger-light-9, #fef0f0);
}.td-name {
  flex: 0 1 auto;
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}.td-url {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}/* 配色与列表页的健康色同口径：同一个状态在两处该长一样 */.td-change .to-ok {
  color: var(--el-color-success);
}.td-change .to-dead {
  color: var(--el-color-danger);
}.td-change .to-auth,
.td-change .to-cert {
  color: var(--el-color-warning);
}.td-change .to-gfw,
.td-change .to-pending {
  color: var(--el-color-info);
}.td-empty {
  padding: 20px 0;
  text-align: center;
  font-size: 13px;
}.td-fold {
  margin-top: 14px;
  font-size: 12px;
}/* 折叠入口是按钮：键盘可达、有焦点环；原来是 span，只有鼠标能点 */.td-fold-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 6px;
  margin-left: -6px;
  border: none;
  border-radius: 4px;
  background: none;
  color: var(--el-color-primary);
  font: inherit;
  cursor: pointer;
}.td-fold-toggle:hover {
  background: var(--el-fill-color-light);
}.td-fold-chevron {
  transition: transform 0.15s;
}.td-fold-chevron.is-open {
  transform: rotate(90deg);
}.td-raw {
  max-height: 300px;
  overflow: auto;
  margin-top: 8px;
  padding: 10px;
  background: var(--el-fill-color-light);
  border-radius: 4px;
  white-space: pre-wrap;
  font-size: 12px;
}</style>

<style>
/* el-dialog 会 teleport 到 body：内部结构够不到 scoped（AGENTS #15），按组件名前缀单开一块。
   限高 + 内滚是本弹窗的骨架：长结果（时间线 + 失败清单）曾把弹窗撑出屏幕，
   footer 永远看不见、只能滚被遮住的页面去看（2026-10-05 实测）——现在头部/底部
   常驻，只有内容区滚。modal-class 挂在 overlay 根上，用它限定作用范围。
   **高度只有这一条链决定**：body → `.td-body` → `.job-timeline` → 时间线列表，
   每一层都要 flex + min-height: 0；中间任何一层自己按视口定高，就会出现第二根滚动条。 */
.task-detail-overlay .el-overlay-dialog {
  overflow: hidden;
}
.task-detail-overlay .task-detail-dialog {
  max-height: 88vh;
  margin-bottom: 0;
  display: flex;
  flex-direction: column;
}
.task-detail-overlay .task-detail-dialog .el-dialog__header {
  flex: 0 0 auto;
}
.task-detail-overlay .task-detail-dialog .el-dialog__body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  /* 批量校验中每 2 秒来一行：没有它，内容刚越过高度的那一刻会冒出滚动条，
     整块文字跟着横跳一下 */
  scrollbar-gutter: stable;
}
.task-detail-overlay .task-detail-dialog .el-dialog__footer {
  flex: 0 0 auto;
}
@media (max-width: 760px) {
  .task-detail-dialog {
    width: 94vw !important;
  }
  .task-detail-overlay .task-detail-dialog {
    max-height: 92vh;
  }
}
</style>
