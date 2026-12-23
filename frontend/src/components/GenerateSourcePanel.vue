<script setup>
// AI 生成的提交件：抽屉的「AI 生成」页签里**只剩输入**。
//
// 分工（2026-10 与调试 / AI 补全对齐成同一条路子）：提交 → 自动弹明细弹窗看过程与
// 结果（`TaskDetailDialog` kind=generate_source）→ 关掉后由壳顶 alert 上的「明细」
// 再呼出。进度、每段规则表、时间线都不在本件——它们是那次运行的明细，不是输入表单
// 的一部分；留在这里就会出现「页签一份进度、弹窗一份进度」的两张观测。
//
// 本件只干三件事：收集输入并提交、盯到终态、把结果体交回父件落表单。
//
// **本件不解析事件流**。进度全部来自任务行的既有字段——`phase`（当前段名）、
// `progress` / `total`（第几段 / 共几段）、`elapsed_ms`（用时），四个数由
// `backend/jobs/generate_source_job.py` 每段开跑时写一次（`runner.update_stage`），
// 读它们的人是明细弹窗那一侧。
import { computed, onMounted, onUnmounted, ref } from "vue";
import { ElMessage } from "element-plus";

import { getJobDetail } from "../api/jobs";
import { generateSource } from "../api/rules";
import { useJvmWarm } from "../composables/useJvmWarm";
import { useJobs } from "../composables/useJobs";
import { jobIsTerminal } from "../utils/jobs";

//: started = 提交成功拿到任务号（父件据此自动弹明细、跑那条 alert）；
//: finished = 盯到终态（父件把 alert 换成「已结束 + 用时」）；
//: generated = 终态结果体里有源（整份回填表单）
const emit = defineEmits(["started", "finished", "generated"]);

const { watchJob, jobById } = useJobs();



const url = ref("");
const bookSourceType = ref(2);
const submitting = ref(false);
const currentJob = ref("");
//: 详情接口取回的任务行。`jobById` 只认识「开着观测流」的任务，到终态就把它删掉——
//: 「跑完没跑完」最后一次的判定只能落在这份兜底上。
const fetchedJob = ref(null);
let stop = null;

const job = computed(() => {
  const live = currentJob.value ? jobById(currentJob.value) : null;
  return live || fetchedJob.value || null;
});
const status = computed(() => String((job.value && job.value.status) || ""));
const done = computed(() => jobIsTerminal(status.value));
const busy = computed(() => submitting.value || (!!currentJob.value && !done.value));

//: 引擎预热的状态（共享组件）：空 = 不显示。
const { hint: engineHint, warmEngine } = useJvmWarm();

onMounted(warmEngine);
onUnmounted(() => {
  if (stop) { stop(); stop = null; }        // 关抽屉就退订：否则这条 SSE 一直挂着（#25）
});

const detailError = ref("");
let finishSent = "";

async function loadDetail(id, fallbackStatus = "") {
  let detail;
  try {
    detail = await getJobDetail(id);
    detailError.value = "";
  } catch (e) {
    detailError.value = "读取生成结果失败：" + e.message;
    ElMessage.error(detailError.value);
    // 终态详情读不到时，壳顶 alert 仍要收到结局，否则一直停在「执行中」
    if (fallbackStatus && finishSent !== String(id)) {
      finishSent = String(id);
      emit("finished", {
        job_id: String(id), status: String(fallbackStatus), elapsed_ms: 0,
      });
    }
    // 已终态：别让 busy 永远锁着表单
    if (fallbackStatus && currentJob.value === String(id)) currentJob.value = "";
    return;
  }
  const row = detail && (detail.job || detail);
  if (row && row.id) fetchedJob.value = row;
  const result = (detail && detail.result) || null;
  // 生成结果只有**由本面板发起**那次才回填表单（父件按这次草稿整份替换）
  if (result && result.source) emit("generated", result);
  // 终态播报一次（首取与终态回调都可能先到，按任务号去重）：壳顶 alert 换两态靠它
  const st = String((row && row.status) || "");
  if (row && jobIsTerminal(st) && finishSent !== String(id)) {
    finishSent = String(id);
    emit("finished", {
      job_id: String(id), status: st,
      elapsed_ms: Number(row.elapsed_ms) || 0,
    });
  }
}

/** 盯住一个任务。
 *
 * 收尾**不能靠「状态变成 done」**：`useJobs` 的 `active` 只存在跑任务（`pending` /
 * `running` / `cancel_requested`），一到终态就把整行删掉——`jobById` 当场变 null，
 * `status` 变空串，那个判据永远等不到终态（实测 2026-10-27：跑完什么都不显示）。
 * `watchJob` 的回调**保证在终态响一次**，用它收尾。
 */
function follow(id) {
  currentJob.value = id;
  if (stop) stop();
  stop = watchJob(id, (state) => {
    const status = (state && state.job && state.job.status) || "";
    void loadDetail(id, status);
  });
  // 开始就先取一次：任务行不必等首帧
  void loadDetail(id);
}

async function submit() {
  const target = url.value.trim();
  if (!target) return;
  submitting.value = true;
  fetchedJob.value = null;
  if (stop) { stop(); stop = null; }
  try {
    const r = await generateSource({
      url: target, book_source_name: "", book_source_type: bookSourceType.value,
    });
    follow(r.job_id);
    emit("started", r.job_id);
  } catch (e) {
    submitting.value = false;
    // 提交失败：原因走到眼前（AGENTS #4），别只把「在跑」的显示收掉了事
    ElMessage.error("提交生成任务失败：" + e.message);
    emit("started", "");   // 父件据此不收 alert
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="gen-panel">
    <div class="gen-row">
      <el-input v-model="url" clearable :disabled="busy"
                placeholder="粘贴带关键词的搜索页地址，如 https://site/search?q=关键词" />
      <!-- 跑一次要两三分钟，中途停的入口在壳顶 alert 与明细弹窗头部——这里不再摆
           「取消」，同一动作两个位置会读成两件事 -->
      <el-button type="primary" :disabled="busy" @click="submit">开始生成</el-button>
    </div>
    <div class="gen-row gen-types">
      <span class="gen-label">类型</span>
      <el-radio-group v-model="bookSourceType" size="small" :disabled="busy">
        <el-radio-button :value="0">小说</el-radio-button>
        <el-radio-button :value="1">听书</el-radio-button>
        <el-radio-button :value="2">漫画</el-radio-button>
        <el-radio-button :value="3">下载</el-radio-button>
      </el-radio-group>
      <span v-if="engineHint" class="gen-engine">{{ engineHint }}</span>
    </div>
    <p v-if="detailError" class="gen-error">{{ detailError }}</p>
  </div>
</template>

<style scoped>.gen-panel { display: flex; flex-direction: column; gap: 12px; margin-bottom: 16px; }.gen-row { display: flex; align-items: center; gap: 10px; }.gen-row .el-input { flex: 1; }.gen-types { gap: 12px; }
.gen-engine { font-size: 12px; color: var(--el-text-color-secondary); }.gen-label { font-size: 13px; color: var(--el-text-color-regular); min-width: 28px; }
.gen-error { margin: 0; font-size: 12px; color: var(--el-color-danger); }</style>
