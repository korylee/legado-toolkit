<!-- 右栏：一个档位行 + 一个视窗。**结果也是一档**（原来是"结果卡 + 材料"两摞上下堆，
     纵向空间被瓜分、还要滚），一次只显示一样东西。
     **判据全在 utils**：结果档的形状与措辞来自 `stepResultView`（判据来自 `debugStepResult`），
     材料档位来自 `debugMaterial.materialTabs`（材料是层的函数），文本展示走 `MaterialViewer`
     （与调试工作台同一个查看器，含页内搜索与高亮）。

     为什么单独成件：这份材料是**同一次任务的结果体**（按任务号取，判据在
     `debugResultCache`），编辑页与任务明细读的是同一份。这里只负责把那份材料摆出来，
     不新增任何判定——层、材料种类、规则是否通过，判据分别在 `page_layer` /
     `debugMaterial` / 引擎。 -->
<script setup>
import { computed, nextTick, ref, watch } from "vue";

import MaterialViewer from "./MaterialViewer.vue";
import StepResultView from "./StepResultView.vue";
import { ruleOutline } from "../api/rules";
import { stepResult } from "../utils/debugStepResult";
import {
  MATERIAL_NOTES,
  materialTabs,
  networkText,
  runtimeText,
} from "../utils/debugMaterial";

const props = defineProps({
  //: 结果体里的这一步（`values` / `structured` / `matched_html` / `verdict` / `runtime`）
  step: { type: Object, default: null },
  //: 这一步的页面（`{id, url, html, len, truncated}`，可能没有）
  page: { type: Object, default: null },
  //: 结果体的运行级材料（接口条目）：只有正文步会挂出来
  network: { type: Array, default: () => [] },
  //: 这次调试的任务号。大纲要按它向后端取（前端不解析 HTML 造第二份）
  jobId: { type: String, default: "" },
  //: 这次调试的通道（`jvm` / `app`）：只用来把「命中片段为什么会空」说准
  channel: { type: String, default: "" },
  loading: { type: Boolean, default: false },
  error: { type: String, default: "" },
});

const summary = computed(() => stepResult(props.step || {}));
const content = computed(() => summary.value.content || null);
const runtime = computed(() => {
  const r = (props.step || {}).runtime;
  return r && typeof r === "object" ? r : null;
});
const stepName = computed(() => String((props.step || {}).name || ""));
//: 这一步有没有命中 DOM（后端 `steps[].matched_html`）：空就不出「命中片段」档
const hasMatched = computed(() => !!String((props.step || {}).matched_html || "").trim());

//: 材料档位：真有的才出（判据在 utils/debugMaterial）
const tabs = computed(() =>
  materialTabs({
    name: stepName.value,
    content: content.value,
    runtime: runtime.value,
    network: props.network,
    matched: hasMatched.value,
  }),
);
//: 档位行：**结果**排头，后面是该步真有的材料（真有的才出，判据同上）
const allTabs = computed(() => [
  { value: "result", label: "结果" },
  ...tabs.value,
]);
//: 默认看「结果」——换了一步先想知道的就是它取到了什么；正在看的这份没了才回落
const material = ref("result");
watch(tabs, (list_) => {
  if (material.value === "result") return;
  if (!list_.some((t) => t.value === material.value)) material.value = "result";
}, { immediate: true });

// —— 大纲：按任务号向后端取（唯一实现 `core.repair.evidence.dom_outline`），按需拉
const outlineText = ref("");
const outlineLoading = ref(false);
const outlineError = ref("");
const outlineTruncated = ref(false);
const outlineFor = ref("");        // 这份大纲是哪一步的
let outlineSeq = 0;                // 竞态保护：切步后迟到的旧应答不得写进新步
async function loadOutline() {
  if (!props.jobId || !stepName.value || outlineLoading.value) return;
  if (outlineFor.value === stepName.value && outlineText.value) return;
  const seq = ++outlineSeq;
  const jobId = props.jobId;
  const step = stepName.value;
  outlineLoading.value = true;
  outlineError.value = "";
  try {
    const out = await ruleOutline({ job_id: jobId, step });
    if (seq !== outlineSeq) return;
    outlineText.value = String((out && out.text) || "");
    outlineTruncated.value = !!(out && out.truncated);
    outlineFor.value = step;
  } catch (e) {
    if (seq !== outlineSeq) return;
    outlineError.value = String((e && e.message) || e);
    outlineText.value = "";
  } finally {
    if (seq === outlineSeq) outlineLoading.value = false;
  }
}
watch(material, (kind) => {
  if (kind === "outline") void loadOutline();
});
watch(() => [props.jobId, stepName.value], () => {
  outlineSeq++;                    // 作废在途那份（它属于上一步/上一任务）
  outlineFor.value = "";
  outlineText.value = "";
  outlineTruncated.value = false;
  outlineError.value = "";
  if (material.value === "outline") void loadOutline();
});

const raw = computed(() => {
  switch (material.value) {
    case "outline": return outlineText.value;
    case "page": return String((props.page && props.page.html) || "");
    case "content": return String((content.value && content.value.fullText) || "");
    case "runtime": return runtimeText(runtime.value || {});
    case "network": return networkText(props.network || []);
    default: return String((props.step || {}).matched_html || "");
  }
});

const materialNote = computed(() => MATERIAL_NOTES[material.value] || "");
const viewerRef = ref(null);         // MaterialViewer 实例：focusOn 用它定位搜索词

/**
 * 宿主用：把某个选择器灌进材料查看器并定位第一处（“点规则框 → 看页面上的选择器”）。
 * 优先页面原文（HTML 里有 class / id），没有再退到大纲、命中片段。
 */
async function focusOn(term) {
  const want = String(term || "").trim();
  if (!want) return;
  const avail = allTabs.value.map((t) => t.value);
  const kind = ["page", "outline", "matched"].find((k) => avail.includes(k));
  if (!kind) return;
  material.value = kind;
  await nextTick();
  viewerRef.value?.focusOn?.(want);
}
defineExpose({ focusOn });

//: 这一档为什么是空的：**不同档位的原因不同**，说成一句"没有材料"等于没说
const emptyHint = computed(() => {
  switch (material.value) {
    case "outline":
      if (outlineLoading.value) return "正在取大纲…";
      if (outlineError.value) return outlineError.value;
      if (!props.jobId) return "大纲要用本机引擎那次调试的页面材料：先跑一次调试";
      return "这一步没有页面材料";
    case "page": return "这一步没有抓到页面";
    case "content": return "这一步没有取到正文文本";
    case "runtime": return "这次没采到运行时形状";
    case "network": return "这次没抓到接口请求";
    default:
      if (props.channel === "app") {
        return "App 调试通道只推文本，拿不到命中片段；改用本机引擎能看到";
      }
      return "本机引擎没有返回命中片段：规则可能一个节点都没选中";
  }
});

//: 各自的自报不全；「原文被截断」只属于页面原文那一份（别的材料套上它会说错）
const truncatedNote = computed(() => {
  if (material.value === "outline") {
    return outlineTruncated.value
      ? "大纲只到前 400 行——后面还有内容，完整结构看「页面原文」"
      : "";
  }
  if (material.value === "page") {
    return props.page && props.page.truncated
      ? `原文 ${props.page.len} 字符，已截断到前 ${props.page.html.length} 字符`
      : "";
  }
  if (material.value === "matched") {
    return /…（已截断/.test(raw.value) ? "命中子树过长，已截断" : "";
  }
  return "";
});
</script>

<template>
  <div class="evp">
    <p v-if="loading" class="evp-muted">正在取这一次调试的结果…</p>
    <p v-else-if="error" class="evp-bad">{{ error }}</p>
    <template v-else>
      <p v-if="!step" class="evp-muted">还没有材料：先跑一次调试</p>
      <template v-else>
        <!-- 档位行：与步骤条同一套按钮（有边框、选中浅底主色）——一次只显示一样，点哪个看哪个 -->
        <div class="evp-bar">
          <div class="evp-tabs">
            <button
              v-for="t in allTabs"
              :key="t.value"
              type="button"
              class="evp-tab"
              :class="{ active: material === t.value }"
              @click="material = t.value"
            >{{ t.label }}</button>
          </div>
        </div>
        <p v-if="materialNote" class="evp-desc">{{ materialNote }}</p>
        <StepResultView v-if="material === 'result'" :step="step"
                        @open-material="(kind) => (material = kind)" />
        <template v-else>
          <p v-if="truncatedNote" class="evp-muted">{{ truncatedNote }}</p>
          <MaterialViewer ref="viewerRef" :raw="raw" search-placeholder="搜索（如 class.content）"
                          :empty-text="emptyHint" />
        </template>
      </template>
    </template>
  </div>
</template>

<style scoped>
.evp { font-size: 12px; }
.evp-muted { margin: 4px 0; color: var(--el-text-color-secondary); }
.evp-bad { color: var(--el-color-danger); }
/* 档位行：与 StepStrip 的 .step-tab 同一套视觉（有边框、选中浅底主色），
   横向可滚不换行——右栏窄时换行会把档位挤成两三排 */
.evp-bar { display: flex; align-items: center; min-width: 0; margin: 0 0 6px; }
.evp-tabs { display: flex; gap: 6px; min-width: 0; overflow-x: auto; }
.evp-tab {
  flex: 0 0 auto;
  padding: 4px 9px;
  border: 1px solid transparent;
  border-radius: var(--app-radius-md, 6px);
  background: transparent;
  color: var(--app-text-secondary, var(--el-text-color-secondary));
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
}
.evp-tab:hover { background: var(--el-fill-color-light, #f5f7fa); }
.evp-tab.active {
  border-color: var(--el-color-primary-light-5, #a0cfff);
  background: var(--el-color-primary-light-9, #ecf5ff);
  color: var(--app-primary, var(--el-color-primary));
}
/* 档位说明：单独一行小字，不重复档名 */
.evp-desc { margin: 0 0 8px; color: var(--el-text-color-secondary); }
</style>