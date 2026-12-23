<script setup>
// 「任务中心」抽屉：**一屏列表 + 一个明细弹窗**。
//
// 它原来是一个主从布局（左表格 + 右详情面板），问题是那两半看的东西时效性不同：
// 列表答「现在在跑什么、历史跑得怎么样」，详情答「这一次到底发生了什么」。
// 挤在一个抽屉里时两边都难受——列表里在跑的任务进度是冻结的（只有被选中的那条会被
// 轮询），而详情面板大半屏被 job_id / 执行方式这类八股字段占着。
//
// 现在：抽屉只做近期任务列表（在跑任务 + 最近保留期），过期任务由后端清理；点行开
// **同一个明细弹窗**（`TaskDetailDialog`）——body 按 kind 分叉在弹窗自己那里，
// 这里不再养第二个弹窗、也没有第二套分派。
//
// 列表里**在跑的任务排在最前**，历史保持 `created_at` 倒序——跑二十分钟的批量
// 校验不该被刚提交的维护任务压出首屏。列收敛成 状态 / 任务 / 摘要 / 操作：进度、
// 结论、阶段合进「摘要」一格，按 kind 取内容（判据在 `utils/jobs.jobRowSummary`，
// 桌面表格与移动卡片共用）。
//
// 列表的**结论摘要**（通过 / 未通过 / 相对上次变化）由后端投影给（见
// `backend/api/jobs.py` 的 `_job_row`）：结果里有 items[:500]，不能进列表响应。
import { ref, computed, watch, onMounted, onUnmounted } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { deleteJob as deleteJobApi, listJobs } from "../api/jobs";
import {
  JOB_CATEGORIES,
  jobCanCancel,
  jobCategoryOf,
  jobIsInFlight,
  jobIsTerminal,
  jobKindLabel,
  jobProgressStatus,
  jobRowSummary,
  jobStatusType,
  jobWhenText,
} from "../utils/jobs";
import { jobStatusText } from "../utils/statusCatalog.js";
import { cancelJobWithConfirm, useJobs } from "../composables/useJobs";
import { useMobile } from "../composables/useMobile";
import TaskDetailDialog from "./TaskDetailDialog.vue";

const props = defineProps({
  modelValue: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue"]);

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit("update:modelValue", v),
});

const { active, activeJobs, upsertJob } = useJobs();

const loading = ref(false);
const jobs = ref([]);
//: 后端下发的列表条数上限；到顶时界面要说明还有更早的没显示
const listLimit = ref(0);
const isMobile = useMobile();
const detailRef = ref(null);
//: 「已跑多久 / 今天还是昨天 / 多久以前」都跟着它走：开着抽屉且有在跑任务时随刷新推进
const now = ref(Date.now());

// ---------------------------------------------------------------- 类目页签
//
// 调试也进任务中心（分类页签把流水账分走）：徽标本来就不排除调试（数得到），
// 列表却排除了（翻不到）——那正是口径分裂，一处显示 N、另一处显示 0。
// 上次看的页签记下来：打开抽屉落回它，不每次都落「全部」。
const JOBS_TAB_KEY = "legado.jobsTab";
const TABS = [
  { key: "all", label: "全部" },
  ...JOB_CATEGORIES.map((c) => ({ key: c.key, label: c.label })),
];
const jobsTab = ref(readTab());

function readTab() {
  try {
    const v = localStorage.getItem(JOBS_TAB_KEY) || "";
    return TABS.some((t) => t.key === v) ? v : "all";
  } catch (e) {
    return "all";
  }
}
watch(jobsTab, (v) => {
  try {
    localStorage.setItem(JOBS_TAB_KEY, v);
  } catch (e) {
    /* 同上 */
  }
});
//: 没登记进任何类目的 kind 落「其他」：页签是排除式过滤，藏起来就找不到了。
//: 过滤在**这一份**做（页面按类目筛），「其他」桶才推得出来——所以 load 不按 kind
//: 过滤，后端只给近期窗口。
const hasOtherTab = computed(() =>
  jobs.value.some((row) => jobCategoryOf(row.kind) === null));
//: 每个页签带条数：不用逐个点开才知哪一页有东西
const tabCounts = computed(() => {
  const counts = { all: jobs.value.length, other: 0 };
  for (const c of JOB_CATEGORIES) counts[c.key] = 0;
  for (const row of jobs.value) {
    const cat = jobCategoryOf(row.kind);
    if (cat) counts[cat] += 1;
    else counts.other += 1;
  }
  return counts;
});
const tabList = computed(() =>
  [...TABS, ...(hasOtherTab.value ? [{ key: "other", label: "其他" }] : [])]
    .map((t) => ({ ...t, count: tabCounts.value[t.key] || 0 })));

//: 在跑的行要有实时进度：列表拿回来的是快照，而进度是提交页的 SSE 在推。
//: 读同一份共享状态（useJobs）而不是自己再轮询一遍——否则同一件事两处各拉一次。
function rowOf(row) {
  const live = active.value.get(row.id);
  return live ? { ...row, ...live } : row;
}

const rows = computed(() => {
  let all = jobs.value.map(rowOf);
  const tab = jobsTab.value;
  if (tab === "other") {
    all = all.filter((r) => jobCategoryOf(r.kind) === null);
  } else if (tab !== "all") {
    all = all.filter((r) => jobCategoryOf(r.kind) === tab);
  }
  // 在跑的置顶，历史保持后端给的 created_at 倒序。
  // 摘要与副行在这里算一次：模板两个分支（桌面表格 / 移动卡片）都读它
  const sorted = [...all].sort(
    (a, b) => Number(jobIsInFlight(b.status)) - Number(jobIsInFlight(a.status)));
  return sorted.map((r) => ({
    ...r,
    summaryCell: jobRowSummary(r),
    when: jobWhenText(r, now.value),
  }));
});

const inFlightCount = computed(
  () => jobs.value.filter((r) => jobIsInFlight(r.status)).length);

async function load() {
  loading.value = true;
  now.value = Date.now();
  try {
    // 调试也进这份列表（分类页签把流水账分走）：徽标本来就不排除调试，列表再排除
    // 就是「徽标数得到、抽屉里翻不到」。不按 kind 过滤——类目在客户端筛，其他桶才推得出来
    const page = await listJobs({ scope: "recent" });
    jobs.value = Array.isArray(page?.items) ? page.items : [];
    //: 上限由后端下发（不在这里写 200）：界面要说明「只显示最近 N 条」
    listLimit.value = Number(page?.limit || 0);
    // **必须写回共享状态**：提交任务的页面刷新之后它的 SSE 就断了，没人再 upsert，
    // 徽标和在跑条会一直空着（批量校验是分钟级，刷新很常见）。列表是唯一还能拿到
    // 「本页刷新前就在跑的 / 别处提交的」任务的来源。
    for (const row of jobs.value) upsertJob(row);
  } catch (e) {
    ElMessage.error("加载任务失败：" + e.message);
  } finally {
    loading.value = false;
  }
}

// 取消：确认框与后果说明走唯一那份（`useJobs.cancelJobWithConfirm`）——批量校验是**块级中止**，
// 说成「立刻停止」会让人以为按钮失灵（文案判据见 utils/jobs 的 jobCancelHint）
async function cancelJob(row) {
  if (await cancelJobWithConfirm(row.id, row.kind)) await load();
}

async function deleteJobRow(row) {
  try {
    await ElMessageBox.confirm("删除后将移除任务记录和结果，不能恢复。", "删除任务", {
      type: "warning", confirmButtonText: "删除", cancelButtonText: "返回",
    });
    await deleteJobApi(row.id);
    ElMessage.success("任务已删除");
    await load();
  } catch (e) {
    if (e !== "cancel" && e !== "close") ElMessage.error("删除任务失败：" + e.message);
  }
}

function openDetail(row) {
  // 所有 kind 走同一个明细弹窗（body 按 kind 分叉在弹窗自己那里）
  if (row && row.id && detailRef.value) detailRef.value.open(row.id);
}

// 有在跑任务时把列表刷一遍：进度靠共享状态是活的，但**新出现的任务**（别处提交的）
// 只有重拉才知道。没有在跑任务就完全不动。
// 计时器**按需启停**：抽屉常驻主布局，onMounted 永久起计时器的话，整个会话
// 都在每 5 秒空醒一次（回调里再判 visible/active 挡住请求，计时器本身还在跑）。
let timer = null;
function syncTicker() {
  const needed = visible.value && active.value.size > 0;
  if (needed && !timer) {
    timer = window.setInterval(() => {
      if (visible.value && active.value.size) {
        now.value = Date.now();
        load();
      }
    }, 5000);
  } else if (!needed && timer) {
    stopTicker();
  }
}
function stopTicker() {
  if (timer) window.clearInterval(timer);
  timer = null;
}

// 打开抽屉时拉一次最新列表
watch(() => props.modelValue, async (open) => {
  if (open) await load();
  syncTicker();
}, { immediate: true });

// 提交任务的页面会 upsert 进共享状态，但列表快照要重拉。
// **抽屉关着就不用拉**：那时没有读者，等在打开时那一次 load 里补（它本来就拉最新）
watch(() => active.value.size, (n, prev) => {
  syncTicker();
  if (visible.value && n !== prev) load();
});

onMounted(() => { load(); syncTicker(); });
onUnmounted(stopTicker);

// 父组件提交完任务后调一下，让列表快照刷新
defineExpose({ refresh: load });
</script>

<template>
  <el-drawer v-model="visible" title="任务中心" direction="rtl" size="min(960px, 96vw)"
             class="jobs-drawer">
    <div class="jobs-toolbar">
      <span class="muted">近期任务</span>
      <span class="chip is-active"><b>{{ inFlightCount }}</b> 进行中</span>
      <span class="grow" />
      <el-button size="small" :loading="loading" @click="load">刷新</el-button>
    </div>

    <!-- 类目页签：全部 / 校验 / 调试 / AI 修复 / 维护（未登记的 kind 落「其他」，不藏）。
         每个页签带条数；上次看的页签记下来，打开抽屉落回它 -->
    <el-radio-group v-model="jobsTab" size="small" class="jobs-tabs">
      <el-radio-button
        v-for="t in tabList"
        :key="t.key"
        :value="t.key"
      >{{ t.label }}<span class="tab-count">{{ t.count }}</span></el-radio-button>
    </el-radio-group>

    <div v-if="isMobile" class="job-cards" v-loading="loading">
      <div v-for="row in rows" :key="row.id" class="job-card" @click="openDetail(row)">
        <div class="job-card-head">
          <el-tag size="small" :type="jobStatusType(row.status)">
            {{ jobStatusText(row.status) }}
          </el-tag>
          <span class="job-card-kind">{{ jobKindLabel(row.kind) }}</span>
          <span class="grow" />
          <span class="muted">{{ row.when }}</span>
        </div>
        <el-progress v-if="row.summaryCell.pct != null" :percentage="row.summaryCell.pct"
                     :stroke-width="7" :status="jobProgressStatus(row.status)" />
        <div class="job-card-foot">
          <span v-if="row.summaryCell.text" class="job-summary"
                :class="'is-' + row.summaryCell.tone" :title="row.summaryCell.text">
            {{ row.summaryCell.text }}
          </span>
          <span v-else class="muted">—</span>
        </div>
      </div>
      <el-empty v-if="!loading && !rows.length" description="这段时间没有任务"
                :image-size="70" />
    </div>

    <el-table v-else class="jobs-table" :data="rows" v-loading="loading" border size="small"
              highlight-current-row @row-click="openDetail">
      <el-table-column label="状态" width="90" align="center">
        <template #default="{ row }">
          <el-tag size="small" :type="jobStatusType(row.status)">
            {{ jobStatusText(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="任务" min-width="160">
        <template #default="{ row }">
          <div class="job-kind">{{ jobKindLabel(row.kind) }}</div>
          <div class="muted job-when">{{ row.when }}</div>
        </template>
      </el-table-column>
      <el-table-column label="摘要" min-width="240">
        <template #default="{ row }">
          <el-progress v-if="row.summaryCell.pct != null" class="row-progress"
                       :percentage="row.summaryCell.pct" :stroke-width="7"
                       :status="jobProgressStatus(row.status)" />
          <!-- 失败原因与校验结论共用这一格：原因优先、留在列表上 -->
          <span v-if="row.summaryCell.text" class="job-summary"
                :class="'is-' + row.summaryCell.tone" :title="row.summaryCell.text">
            {{ row.summaryCell.text }}
          </span>
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="140" align="center">
        <template #default="{ row }">
          <el-button link type="primary" size="small" @click.stop="openDetail(row)">
            明细
          </el-button>
          <!-- 在跑的能就地取消：不必先点开弹窗（取消的后果说明在确认框里按类型给） -->
          <el-button v-if="jobIsInFlight(row.status) && jobCanCancel(row.kind)" link type="warning"
                     size="small" @click.stop="cancelJob(row)">
            取消
          </el-button>
          <el-button v-if="jobIsTerminal(row.status)" link type="danger" size="small"
                     @click.stop="deleteJobRow(row)">
            删除
          </el-button>
        </template>
      </el-table-column>
      <template #empty>
        <el-empty description="这段时间没有任务" :image-size="70" />
      </template>
    </el-table>

    <p v-if="listLimit && jobs.length >= listLimit" class="muted jobs-cap">
      只显示最近 {{ listLimit }} 条，更早的任务不在列表里。
    </p>

    <TaskDetailDialog ref="detailRef" @changed="load" />
  </el-drawer>
</template>

<style scoped>
.jobs-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
  flex: 0 0 auto;
}
.jobs-toolbar .grow { flex: 1 1 auto; }
/* 统计胶囊用全局 `.chip` 的骨架视觉（任务明细、执行方式、统计条筛选共用）：
   原来这里另写一份，padding 与那边漂成 3px 8px / 3px 10px，
   还挂着一个没定义的 active class */
.jobs-tabs { margin-bottom: 10px; flex: 0 0 auto; }
.jobs-tabs .tab-count { margin-left: 4px; font-size: 11px; opacity: 0.75; }
.jobs-table { flex: 1 1 auto; min-height: 0; }
.jobs-table :deep(.el-table__body tr) { cursor: pointer; }
.jobs-table :deep(.el-button) { padding: 2px 3px; }
.jobs-table :deep(.el-tag) { border-radius: 999px; }
.job-kind { font-size: 13px; font-weight: 600; }
.job-when { font-size: 12px; }
.row-progress { margin-bottom: 2px; }
.row-progress :deep(.el-progress__text) { display: none; }
.job-summary {
  display: inline-block; max-width: 100%;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  vertical-align: bottom;
}
.job-summary.is-error { color: var(--el-color-danger); }
.job-summary.is-bad { color: var(--el-color-danger); }
.jobs-cap { margin: 8px 2px 0; font-size: 12px; flex: 0 0 auto; }

.job-cards { flex: 1 1 auto; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; }
.job-card {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 10px 12px;
  cursor: pointer;
}
.job-card-head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.job-card-head .grow { flex: 1 1 auto; }
.job-card-kind { font-size: 13px; font-weight: 600; }
.job-card-foot {
  display: flex; gap: 10px; flex-wrap: wrap;
  margin-top: 6px; font-size: 12px;
}

@media (max-width: 760px) {
  .jobs-table :deep(.el-table__body-wrapper) { font-size: 12px; }
}
</style>

<style>
/* el-drawer 会 teleport 到 body，抽屉本身不承担滚动；滚动交给表格（桌面）与
   卡片列表（移动）。抽屉体是 **flex 列**：头部行（工具条/类目页签）固定，
   列表用 flex 撑满剩余高度——写死 calc(100% - N) 的话，头部每加一行就要
   改一次数字，漏改的表现正是「列表底部被裁掉、滚不到」（移动端真踩过） */
.jobs-drawer .el-drawer__body {
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
</style>
