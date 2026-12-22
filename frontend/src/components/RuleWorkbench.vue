<!-- 编辑页「规则配置」页签：步骤条 + 左改规则 / 右看证据。判据都在共享件里
     （`utils/stepStrip` / `utils/debugSteps` / `utils/verifyFreshness` / 快验走
     `utils/ruleVerify`），本件只摆 DOM 与交互。

     `form` 只读用：字段行的 v-model 直接写它的嵌套字段（父件的深度 watch 落草稿），
     助手结果回填走 `applyAssistantResult`（草稿修订号冲突保护 + workspace 撤销记录）。 -->
<script setup>
import { ref, computed, watch, nextTick, onMounted, onUnmounted, inject, provide } from "vue";
import { ElMessage } from "element-plus";
import { QuestionFilled } from "@element-plus/icons-vue";

import { getJobDetail } from "../api/jobs";
import { applyHeader, imageProbe } from "../api/rules";
import { useMobile } from "../composables/useMobile";
import RuleField from "./RuleField.vue";
import StageAssistantBar from "./StageAssistantBar.vue";
import EvidencePanel from "./EvidencePanel.vue";
import StepStrip from "./StepStrip.vue";
// 运行事实（层 / 材料来源 / 渲染 / 登录态 / 异常告警）：与调试视图同一份判据
import RunFacts from "./RunFacts.vue";
import { selectorSearchTerm } from "../utils/ruleSelector";
import TaskDetailDialog from "./TaskDetailDialog.vue";
// 步骤名 → 中文的**唯一**一份（工作区共用），别再在本组件里写第二份
import { STEP_LABELS, AUTOFILL_RULE_FIELDS, RULE_FIELD_DEFS, aiFieldOptions } from "../utils/steps";
// 书源类型的键名（"manga"…）从后端下发的枚举取：这个枚举前端抄错过一次，
// 所以「是不是漫画源」也只能问它，不许写死 2（AGENTS #7）
import { typeKeyOf } from "../utils/tags";
// 调试会话（ux-debug-session 第二期）。key 的拼装在后端 core/debug_keys，
// 前端只发 target + query
import { useDebugSession, STEP_TARGETS } from "../composables/useDebugSession";
import { useJvmWarm } from "../composables/useJvmWarm";
// 「这一步上次跑到哪」的唯一来源：会话结果 → 工作区材料（刷新后只剩后者）
import { mergedSteps, stepUrlOf } from "../utils/debugSteps";
// 步骤条的条目判据（与调试工作台同一份）
import { stripItems } from "../utils/stepStrip";
// 快验（0 成本、不发请求）：只回答「选不选得中」
import { verifyFieldRule } from "../utils/ruleVerify";
// 引擎那次的观测（结论行的初值）
import { structuredList } from "../utils/debugStepResult";
// 与上次相比（同一份判据，工作台也用）
import { compareRuns } from "../utils/debugCompare";
// 阶段助手：工作区级按步骤状态（plan / 任务 / 结果 / 重挂），观测只走 useJobs
import { useStageAssistant } from "../composables/useStageAssistant";
import { assistantProgress } from "../utils/assistant";
// 「下一步做什么」的取词与唯一主动作（判据在后端 core/agent_plan，前端只送事实）
import { gapLine, primaryView } from "../utils/agentPlan";
// 页面层与 WebView 能力边界：都是**运行级事实**，判据在后端 / 共享件
// 完整结果体（按任务号懒取）：last-debug 只回元数据，看证据要用任务行里的那份
import { debugResult } from "../utils/debugResultCache";
import { SOURCE_WORKSPACE_KEY } from "../composables/useSourceWorkspace";

const props = defineProps({
  //: 草稿对象（只读用）
  form: { type: Object, required: true },
  //: 当前规则子页签。页签壳归父件，本件只双向绑定
  activeRuleTab: { type: String, default: "search" },
  //: 写入口（父件的 setPath：整对象替换，保证 watch(form) 认得出改动）
  updateField: { type: Function, required: true },
  //: 助手结果回填草稿入口（含修订号冲突保护 / workspace 撤销记录）
  applyAssistantResult: { type: Function, required: true },
  //: 撤销最近一次助手改动
  undoAssistant: { type: Function, required: true },
});
const emit = defineEmits(["update:activeRuleTab", "ran"]);

const workspace = inject(SOURCE_WORKSPACE_KEY);
if (!workspace)
  throw new Error("RuleWorkbench must be mounted under MainLayout");
const isMobile = useMobile();
//: 重新调试的前提与壳同一条判据（有草稿时只认草稿的地址）
const canDebug = computed(() => workspace.canDebug.value);
const { ready: engineReady, warming: engineWarming, hint: engineHint,
        warmEngine } = useJvmWarm();
const engineBlocked = computed(() => !engineReady.value);

const {
  result: testResult,
  query: debugQuery,
  env: jvmEnv, envLoading: jvmEnvLoading,
  startRun,
  //: 在途运行：运行条要说清在等什么（取消在父件那条全局运行条上）
  running,
  //: 与上次相比的基线（会话级单例，工作台与编辑页看的是同一条）
  compare,
} = useDebugSession();

//: 重跑与定位要用的「上次结果」有两份：会话里刚跑完的那份（字段最全）、工作区记着的
//: 最近一次材料（壳从 last-debug 查回，刷新后仍在）。**合并判据只在 utils/debugSteps
//: 一处**——这里各自挑一份的话，就是「明明有材料却说没有」那个误导的来源。
const debugSources = computed(() => ({
  result: testResult.value,
  material: workspace.state.debug,
}));

// —— 规则页签的四步：步骤条（共享件）+ 原地跑
//: 页签名 → 结果步名。结果步名只有后端一套（`core.debug_steps`），这张表只把页签对上它
const EVIDENCE_STEP = { search: "search", detail: "bookUrl", toc: "toc", content: "content" };
//: 步骤条固定按这个顺序摆四格（与后端产出的步骤顺序一致）：没跑过的也给一格
const RULE_STEPS = ["search", "bookUrl", "toc", "content"];

//: 与上次相比（判据在 utils/debugCompare，与工作台同一份）：重跑不清场，差异说清
const diffRows = computed(() => (compare.value && compare.value.prev
  ? compareRuns(compare.value.prev, testResult.value) : []));
const diffByName = computed(() => Object.fromEntries(
  diffRows.value.map((d) => [d.name, d]),
));
//: 步骤条条目：来源是**会话结果 + 工作区材料**的合并（`utils/debugSteps`，唯一一份判据），
//: 所以刷新后仍显示上次跑出来的结论，而不是四格全灰；差异芯片给「与上次相比」那一列
const ruleStripItems = computed(() => {
  const byName = Object.fromEntries(
    mergedSteps(debugSources.value).map((s) => [String(s.name), s]),
  );
  return stripItems({
    steps: RULE_STEPS.map((name) => byName[name] || { name }),
    diffByName: diffByName.value,
  });
});
//: 点步骤条 = 换子页签（两套名字的映射只有上面那张表）
function selectRuleStep(stepName) {
  const tab = Object.keys(EVIDENCE_STEP).find((k) => EVIDENCE_STEP[k] === stepName);
  if (tab) emit("update:activeRuleTab", tab);
}
//: 单步动作**按对象取名**（调试正文 / 调试详情 / 调试目录）：动作名不点对象，没人知道跑的是哪一步
const stepLabel = computed(() => STEP_LABELS[evidenceStepName.value] || "");

//: 起跑点菜单：四项就是 App 的 key 语法那四档（`core/debug_keys`；`++` 起跑会自动接着跑后续段）。
//  文案统一成「从〈段名〉开始调试」：段名只标**起点**，起点往后全跑。
//  不写「调试〈段名〉」——那会被读成「只跑这一段」，而末段（正文）两种写法又等价，
//  一个动作就有了两个名字与两个入口。主按钮固定「从搜索开始调试」。
const START_FROM = [
  { step: "search", label: "从搜索开始调试", runs: "搜索 → 详情 → 目录 → 正文" },
  { step: "bookUrl", label: "从详情开始调试", runs: "详情 → 目录 → 正文" },
  { step: "toc", label: "从目录开始调试", runs: "目录 → 正文" },
  { step: "content", label: "从正文开始调试", runs: "只正文" },
];
const startOptions = computed(() => {
  const busy = running.value ? "正在调试：等它结束或取消后再试"
    : (engineBlocked.value ? (engineWarming.value ? "正在准备引擎，稍等" : "引擎还没就绪") : "");
  return START_FROM.map((it) => {
    // 从某步起跑要先有那一步的页面地址——它来自上一次材料，没有就起不来
    const lack = it.step === "search" || stepUrlOf(it.step, debugSources.value)
      ? ""
      : `${STEP_LABELS[it.step] || it.step}还没有可用的页面地址：先从更上游开始调试一次`;
    return { ...it, disabled: !!busy || !!lack, title: busy || lack || `会跑：${it.runs}` };
  });
});

function startFrom(step) {
  if (running.value) return undefined;
  return step === "search" ? runChain() : rerunFromStep(step);
}

//: 正文图片的显示宽窄（`ruleContent.imageStyle`）。上游 `ContentRule` 的注释是判据：
//  默认「居中」、FULL 才是「最大宽度」。漫画源一般要 FULL，否则阅读时图片偏小——
//  这是**惯例不是错误**（有人合法地要居中），所以恒显示问号、只有漫画源未选 FULL 才变黄。
const imageStyleNeedsFull = computed(() => typeKeyOf(props.form.bookSourceType) === "manga"
  && String((props.form.ruleContent || {}).imageStyle || "") !== "FULL");
const imageStyleHint = "正文图片怎么显示：留空 = 居中，FULL = 最大宽度。"
  + "漫画源一般要选 FULL，否则阅读时图片偏小。";

const assistant = useStageAssistant();
const detailDialog = ref(null);
const ruleFormRef = ref(null);

/** 字段路径（`ruleBookInfo.name` / 顶层 `header`）读写：AI 落框与「用户填过的不覆盖」都要它 */
function pathValue(path) {
  const [group, key] = String(path || "").split(".");
  if (!group) return "";
  const bag = props.form[group];
  if (!key) return bag ?? "";
  return bag && typeof bag === "object" ? bag[key] : "";
}

/**
 * AI 那一轮的结果落进表单（整组与单字段都走这里）。
 *
 * 后端这一轮**可能改了源本身**（自动加了 `webView` 选项）：那种情况整份交回草稿——
 * 只落字段的话，事件说「已加」而那条 URL 规则还是原样，下次在 App 里读仍是占位图。
 */
const pendingHeader = ref(null);
const headerApplying = ref(false);
const pendingHeaderText = computed(() =>
  Object.entries((pendingHeader.value && pendingHeader.value.extra) || {})
    .map(([k, v]) => k + "=" + v).join("；"));


async function commitPendingHeader() {
  const item = pendingHeader.value;
  if (!item) return;
  if (running.value) { ElMessage.warning("当前有调试在跑，结束后再补请求头"); return; }
  const content = imageContent.value;
  if (!content.trim()) { ElMessage.warning("没有可用的图片地址：先调试正文"); return; }
  pendingHeader.value = null;
  headerApplying.value = true;
  try {
    const res = await applyHeader({
      source: props.form, content,
      page_url: String((evidenceStep.value && evidenceStep.value.url) || ""),
      required_header: { ...(item.extra || {}) },
    });
    if (res && res.status === "applied" && res.source) {
      const rule = String(((res.source.ruleContent || {}).content) || "");
      if (rule) props.updateField("ruleContent.content", rule);
      if (res.source.header !== undefined) props.updateField("header", res.source.header);
      ElMessage.success(res.scope === "image"
        ? "已补上图片 Referer（写进正文规则，页面请求不受影响）"
        : "已补上请求头（写进扩展配置 · header，图片已复核可加载）");
    } else {
      ElMessage.warning("没能补上请求头：" + String((res && res.reason) || "复核没过，已回滚"));
    }
  } catch (e) {
    ElMessage.warning("补请求头失败：" + String((e && e.message) || e));
  } finally {
    headerApplying.value = false;
  }
}


// —— 字段结论：**宿主算好给字段**（字段自己不再存事实，免得两个事实源）
const fieldFacts = ref({});       // 字段路径 → {count, values, error}（null = 未验）
const suggestedRules = ref({});   // 字段路径 → AI 建议值（底纹判据）
//: 改完一条规则，等这么久没有新改动才去验（连续输入不该连发请求）
const VERIFY_IDLE_MS = 800;
const verifyTimers = new Map();
const verifyGen = new Map();      // 字段路径 → 代次（迟到的旧应答不许覆盖）

/** 这一行的快验目标：`{step, key}`，没有就 null。判据三道：
 *  ① `verify: "none"` 的行取的不是单值（如正文的下一页链接是一组链接），拿单值口径去验
 *     会得出方向相反的结论；`fact: "none"` 的行（如 webJs）压根没有单值事实可摆；
 *  ② **步骤按落点表反查**（`AUTOFILL_RULE_FIELDS`，后端 `_FIELD_PATHS` 的镜像）——
 *     `ruleSearch.bookUrl` 在落点表里属于 **search** 段（`("search","book_url")`），
 *     而 `RULE_FIELD_DEFS` 给这行标的 `step` 是 bookUrl（那张表说的是它在界面上归哪一步）；
 *     按后者去问，后端收到的是「bookUrl 段的 ruleSearch.bookUrl」——它对不上任何落点；
 *  ③ 落点表里没有这条路径就不验：后端不认的字段没有快验可言（AGENTS #4）。 */
function verifyTarget(field) {
  const def = RULE_FIELD_DEFS.find((d) => d.field === field);
  if (!def || def.verify === "none" || def.fact === "none") return null;
  for (const [step, map] of Object.entries(AUTOFILL_RULE_FIELDS)) {
    if (Object.values(map || {}).includes(field)) return { step };
  }
  return null;
}

/** 规则改过：旧结论立刻作废（它描述的是旧规则），并排一次重验 */
function touched(field) {
  workspace.ackField(field);
  if (fieldFacts.value[field]) {
    fieldFacts.value = { ...fieldFacts.value, [field]: null };
  }
  // 连续输入只排一次：每次都把上一个计时撤掉
  const timer = verifyTimers.get(field);
  if (timer) clearTimeout(timer);
  verifyTimers.set(field, setTimeout(() => {
    verifyTimers.delete(field);
    void verifyField(field);
  }, VERIFY_IDLE_MS));
}

async function verifyField(field) {
  const jobId = evidenceJobId.value;
  const rule = String(pathValue(field) || "").trim();
  const target = verifyTarget(field);
  // 没有材料 / 空规则 / 这一行没有快验口径：不验，也不摆一个假的「0」
  if (!jobId || !rule || !target) return;
  const seq = (verifyGen.get(field) || 0) + 1;
  verifyGen.set(field, seq);
  fieldFacts.value = {
    ...fieldFacts.value,
    [field]: { count: 0, values: [], error: "", loading: true },
  };
  const got = await verifyFieldRule({ jobId, step: target.step, field, rule });
  if (verifyGen.get(field) !== seq || evidenceJobId.value !== jobId) return;   // 期间又改过 / 换了材料：结论已过期
  fieldFacts.value = { ...fieldFacts.value, [field]: got };
}

/** 随调试结果免费带回的初选建议：标成「建议值」，并**只填空**（不覆盖用户写的） */
function applySuggestions(step) {
  const rows = (step && step.autofill && step.autofill.fields) || [];
  const map = AUTOFILL_RULE_FIELDS[evidenceStepName.value] || {};
  const next = {};
  for (const row of rows) {
    const path = map[row.field];
    if (!path || !row.rule) continue;
    next[path] = String(row.rule);
  }
  suggestedRules.value = next;
  for (const [path, rule] of Object.entries(next)) {
    if (!String(pathValue(path) || "").trim()) props.updateField(path, rule);
  }
}

/** 引擎这次跑出来的观测**就是结论**，不用再调一次快验：
 *  列表步按列统计（列名与落点表的字段名同一套），单本/正文步直接读 structured 的那一格。
 *  只写**还没有结论**的行：已有的结论要么是同一份材料上更早的观测，要么是用户改完刚验的。 */
function seedFactsFromEngine(step) {
  const name = String((step && step.name) || "");
  const map = AUTOFILL_RULE_FIELDS[name] || {};
  const next = { ...fieldFacts.value };
  const list = structuredList(step);
  if (list) {
    for (const col of list.columns) {
      const path = map[col.key];
      if (!path || next[path] !== undefined) continue;
      const values = list.rows.map((r) => String(r[col.key] || "")).filter(Boolean);
      next[path] = { count: values.length, values: values.slice(0, 5), error: "" };
    }
  } else {
    const structured = (step && step.structured) || null;
    const item = structured && Array.isArray(structured.items)
      ? structured.items[0] : structured;
    for (const [key, path] of Object.entries(map)) {
      if (next[path] !== undefined) continue;
      const value = item ? String(item[key] == null ? "" : item[key]) : "";
      if (value) next[path] = { count: 1, values: [value], error: "" };
    }
  }
  fieldFacts.value = next;
}

//: 字段行向宿主取「这一行的结论 / 是不是未改过的建议 / 规则改过了」
provide("ruleFacts", {
  factOf: (field) => fieldFacts.value[field] || null,
  isSuggested: (field, value) => {
    const want = suggestedRules.value[field];
    return !!want && String(value || "") === String(want);
  },
  touched,
  //: 本次助手改动过的字段：字段行给「AI 修改」高亮
  isAssistantChanged: (field) => {
    const target = String(field || "");
    const changed = workspace.state.assistantChanged || [];
    return changed.some((p) => p === target || p.startsWith(target + ".")
                            || target.startsWith(p + "."));
  },
  //: 点规则框 → 让右栏材料按这条选择器定位（RuleField 的 focus 事件转过来）
  inspect: (value) => inspectRule(value),
});

onUnmounted(() => {
  for (const timer of verifyTimers.values()) clearTimeout(timer);
  verifyTimers.clear();
});

//: 「下一步做什么」只由后端判（`core/agent_plan`）：四步都问，前端只消费 gap 与
//: primary_action；计划/任务/结果/重挂在 `useStageAssistant` 的步骤状态里。
const assistantState = computed(() => assistant.stateFor(evidenceStepName.value));
const plan = computed(() => assistantState.value.plan);
const planLine = computed(() => gapLine(plan.value, { stepLabel: stepLabel.value }));
const planView = computed(() => primaryView(plan.value, { stepLabel: stepLabel.value }));
const job = computed(() => assistant.jobView(evidenceStepName.value));
const progress = computed(() => assistantProgress(job.value.events, job.value.status));
const undo = computed(() => {
  const entry = workspace.undoMeta.value;
  return entry && (!entry.step || entry.step === evidenceStepName.value) ? entry : null;
});
const resultChanges = computed(() => {
  const st = assistantState.value;
  if (st.conflict && st.pending && Array.isArray(st.pending.changes)) return st.pending.changes;
  if (st.applied && undo.value && Array.isArray(undo.value.changes)
      && undo.value.changes.length) return undo.value.changes;
  if (st.result && Array.isArray(st.result.changes)) return st.result.changes;
  return [];
});
//: 只有真正影响判据的草稿字段进入 plan 请求与触发（改名/备注/分组不会让判据重算）
const planSource = computed(() => {
  const f = props.form || {};
  return {
    bookSourceUrl: String(f.bookSourceUrl || ""),
    bookSourceType: Number(f.bookSourceType || 0),
    enabledCookieJar: !!f.enabledCookieJar,
    searchUrl: String(f.searchUrl || ""),
    exploreUrl: String(f.exploreUrl || ""),
    ruleSearch: f.ruleSearch || {},
    ruleBookInfo: f.ruleBookInfo || {},
    ruleToc: f.ruleToc || {},
    ruleContent: f.ruleContent || {},
  };
});

function reloadPlan(clear = true) {
  const step = evidenceStepName.value;
  if (!step) return;
  void assistant.loadPlan(step, {
    debugJobId: evidenceJobId.value,
    source: planSource.value,
  }, { clear });
}
function schedulePlanReload() {
  const step = evidenceStepName.value;
  if (!step) return;
  assistant.schedulePlan(step, {
    debugJobId: evidenceJobId.value,
    source: planSource.value,
  });
}

const evidence = ref(null);          // 这次调试的完整结果体（按任务号懒取）
const evidenceLoading = ref(false);
const evidenceError = ref("");
let evidenceSeq = 0;                 // 竞态保护：换任务号后迟到的旧应答不得覆盖
const evidenceRef = ref(null);       // 右栏证据面板：点规则框时把选择器送去材料里定位

/** 点某个规则输入框 → 右栏切到页面材料并按选择器定位（焦点事件经 ruleFacts.inspect 转来） */
function inspectRule(value) {
  const term = selectorSearchTerm(value);
  if (term) evidenceRef.value?.focusOn?.(term);
}

const evidenceStepName = computed(() => EVIDENCE_STEP[props.activeRuleTab] || "");
//: AI 补全字段选择器：只列当前步骤、与后端 FILL_SPECS 同口径的可补字段
const fieldOptions = computed(() => aiFieldOptions(evidenceStepName.value));
//: 当前证据读的是哪一次任务的结果体（壳在调试跑完时把任务号写进工作区材料）
const evidenceJobId = computed(
  () => String((workspace.state.debug || {}).jobId || ""),
);
/** 这次调试实际会发的请求（后端 RequestIdentity；仅本机引擎有）。 */
const evidenceRequest = computed(() => (evidence.value && evidence.value.request) || null);
const evidenceRequestHeaders = computed(() =>
  Object.keys((evidenceRequest.value && evidenceRequest.value.headers) || {}).join("、"));

let autoSelectedJob = "";

/** 调试结果任一失败时，定位到最早失败步；失败步由后端 plan 判定。 */
async function locateEarliestFailure(jobId, result) {
  const observed = (result && Array.isArray(result.steps) ? result.steps : [])
    .map((step) => String((step && step.name) || ""))
    .filter(Boolean);
  if (!observed.length) return;
  const step = await assistant.firstFailedStep({
    debugJobId: jobId, source: planSource.value, steps: observed,
  });
  if (!step) return;
  const tab = Object.keys(EVIDENCE_STEP).find((key) => EVIDENCE_STEP[key] === step);
  if (tab && tab !== props.activeRuleTab) emit("update:activeRuleTab", tab);
}

/** 回填后的收尾：AI 补全只回填草稿；自动修复继续自动重跑整链复核下游。 */
function afterAssistantApplied(payload = {}) {
  if (!payload || payload.kind !== "repair") return;
  nextTick(() => {
    if (!engineReady.value || running.value) return;
    void runChain();
  });
}

async function loadEvidence() {
  const jobId = evidenceJobId.value;
  const seq = ++evidenceSeq;
  if (!jobId) {
    autoSelectedJob = "";
    evidence.value = null;
    evidenceLoading.value = false;
    evidenceError.value = "";
    return;
  }
  evidenceLoading.value = true;
  evidenceError.value = "";
  try {
    const got = await debugResult(jobId, getJobDetail);
    if (seq === evidenceSeq) {
      evidence.value = got;
      if (autoSelectedJob !== jobId) {
        autoSelectedJob = jobId;
        void locateEarliestFailure(jobId, got);
      }
    }
  } catch (e) {
    if (seq === evidenceSeq) {
      evidence.value = null;
      evidenceError.value = "取这次调试的结果失败：" + String((e && e.message) || e);
    }
  } finally {
    if (seq === evidenceSeq) evidenceLoading.value = false;
  }
}

//: 换任务才重取：结果体按任务号取
watch(evidenceJobId, loadEvidence, { immediate: true });
//: 「下一步做什么」跟着这一步、这份材料、这份草稿变（后端只给 gap / primary_action）
watch([() => props.activeRuleTab, evidenceJobId, evidence], () => {
  reloadPlan(true);
});
//: 影响判据的草稿规则/URL 规则变了：防抖重问（stale / rule_empty / 材料可用性跟着变）
watch(planSource, () => schedulePlanReload(), { deep: true });
//: 换了一次调试：旧助手结论作废；刷新后把仍在跑的阶段助手挂回对应步骤
watch(evidenceJobId, (id, old) => {
  if (old !== undefined && id !== old) assistant.resetResults();
  if (id) resumeAssistant();
});

const evidenceStep = computed(() => {
  const name = evidenceStepName.value;
  if (!name || !evidence.value) return null;
  return (evidence.value.steps || []).find((s) => s && s.name === name) || null;
});
const imageProbeResult = ref(null);
const imageProbeLoading = ref(false);
const imageProbeError = ref("");
let imageProbeSeq = 0;

/** 内容步的结构化正文。图片地址抽取统一在后端（core.content_images），前端不再自解析一份。 */
const imageContent = computed(() => {
  const structured = (evidenceStep.value && evidenceStep.value.structured) || {};
  return String(structured.content || "");
});
const canProbeImages = computed(
  () => props.activeRuleTab === "content" && /<img|https?:\/\//i.test(imageContent.value));
//: 同一任务同页同首图才算同一份；内容等长但换了图也要重探。
const imageProbeKey = computed(() => {
  if (!canProbeImages.value) return "";
  return [evidenceJobId.value, String((evidenceStep.value && evidenceStep.value.url) || ""),
          imageContent.value].join("\n");
});
const imageProbeNote = computed(() => {
  if (imageProbeError.value) return imageProbeError.value;
  const r = imageProbeResult.value;
  if (!r) return "";
  return r.verdict === "usable" ? "图片可加载" : (r.verdict === "absent" ? "没有图片地址" : "图片地址本机无法判定");
});

async function runImageProbe(force = false) {
  if (!canProbeImages.value || imageProbeLoading.value) return;
  const seq = ++imageProbeSeq;
  imageProbeLoading.value = true;
  imageProbeError.value = "";
  try {
    const res = await imageProbe({
      source: props.form, content: imageContent.value,
      page_url: String((evidenceStep.value && evidenceStep.value.url) || ""),
      force: Boolean(force),
    });
    if (seq !== imageProbeSeq) return;   // 期间换了任务/页/首图：迟到的旧应答不得写回
    imageProbeResult.value = res;
    if (force) {
      ElMessage({ type: res.verdict === "usable" ? "success" : "warning",
                  message: imageProbeNote.value, duration: 2500 });
    }
    if (res && res.required_header && Object.keys(res.required_header).length) {
      pendingHeader.value = { extra: { ...res.required_header },
                             merged: String(res.merged_header || ""),
                             error: String(res.header_error || "") };
    } else {
      pendingHeader.value = null;
    }
  } catch (e) {
    if (seq !== imageProbeSeq) return;
    imageProbeResult.value = null;
    imageProbeError.value = "图片地址探测失败：" + String((e && e.message) || e);
  } finally {
    if (seq === imageProbeSeq) imageProbeLoading.value = false;
  }
}

//: 内容步调试完自动探一次（同 job/页/首图只探一次）；按钮用于手动重查。
watch(imageProbeKey, (key) => {
  imageProbeSeq += 1;                 // 作废在途的旧应答
  imageProbeLoading.value = false;
  imageProbeResult.value = null;
  imageProbeError.value = "";
  pendingHeader.value = null;
  if (!key) return;
  void runImageProbe();
}, { immediate: true });

//: 换了材料（另一次调试）：所有结论都作废——它们描述的是上一份页面材料
watch(() => evidenceJobId.value, () => {
  fieldFacts.value = {};
  // 在途快验也算旧材料的：撤掉待发的重验并换代，迟到的应答不得写回
  for (const timer of verifyTimers.values()) clearTimeout(timer);
  verifyTimers.clear();
  for (const k of verifyGen.keys()) verifyGen.set(k, (verifyGen.get(k) || 0) + 1);
});
//: 建议值与引擎观测跟着「这一步 + 这份材料」走：换步换一套；观测只补还没有结论的行
watch([() => props.activeRuleTab, evidence], () => {
  if (!evidenceStep.value) {
    suggestedRules.value = {};
    return;
  }
  applySuggestions(evidenceStep.value);
  seedFactsFromEngine(evidenceStep.value);
});
//: 结果体的页面键是 `id`（`last-debug` 的元数据才是 `page_id`）——两侧都认
const evidencePage = computed(() => {
  const pageId = String((evidenceStep.value && evidenceStep.value.page_id) || "");
  if (!pageId || !evidence.value) return null;
  return (evidence.value.pages || []).find(
    (p) => p && String(p.id || p.page_id || "") === pageId,
  ) || null;
});

function snapshotForm() {
  return JSON.parse(JSON.stringify(props.form || {}));
}

function focusRuleForm() {
  const root = ruleFormRef.value && ruleFormRef.value.$el;
  const inputs = root ? Array.from(root.querySelectorAll("input, textarea")) : [];
  const input = inputs.find((el) => el && el.offsetParent !== null);
  if (input && typeof input.focus === "function") {
    input.focus();
    return;
  }
  ElMessage.info("在当前规则表单里手动修改这一步的规则");
}

function resumeAssistant() {
  void assistant.resume({
    debugJobId: evidenceJobId.value,
    steps: RULE_STEPS,
    source: snapshotForm(),
    baseRevision: workspace.state.draftRevision,
    applyResult: props.applyAssistantResult,
    onApplied: afterAssistantApplied,
  });
}

/** 卡片主按钮的唯一分派：动作种类完全来自后端 primary_action。 */
async function runPrimaryAction(payload = {}) {
  const view = planView.value;
  if (!view) return;
  const step = evidenceStepName.value;
  if (!step) return;
  if (view.kind === "ai_assist") {
    const fields = Array.isArray(payload && payload.fields) ? payload.fields : null;
    await assistant.startStageAssistant({
      step,
      debugJobId: evidenceJobId.value,
      keyword: debugQuery.value,
      source: snapshotForm(),
      baseRevision: workspace.state.draftRevision,
      applyResult: props.applyAssistantResult,
      ...(fields && fields.length ? { fields } : {}),
    });
    return;
  }
  if (view.kind === "auto_fix") {
    await assistant.startRepair({
      step,
      debugJobId: evidenceJobId.value,
      keyword: debugQuery.value,
      source: snapshotForm(),
      baseRevision: workspace.state.draftRevision,
      applyResult: props.applyAssistantResult,
      onApplied: afterAssistantApplied,
    });
    return;
  }
  if (view.kind === "rerun") return rerunFromStep(step);
  if (view.kind === "debug") {
    const url = stepUrlOf(step, debugSources.value);
    if (view.render && step !== "search") {
      if (!url) {
        ElMessage.warning(`${STEP_LABELS[step] || step}还没有可用的页面地址：先从搜索开始调试一次`);
        return undefined;
      }
      return debugRun({ target: STEP_TARGETS[step], query: url, render: true });
    }
    if (step === "search" || !url) return runChain();
    return rerunFromStep(step);
  }
  if (view.kind === "edit") return focusRuleForm();
  return undefined;
}

function cancelAssistant() {
  void assistant.cancel(evidenceStepName.value);
}

function forceApplyAssistant() {
  void assistant.forceApply(evidenceStepName.value, props.applyAssistantResult,
                           afterAssistantApplied);
}

function undoAssistantChange() {
  if (!props.undoAssistant()) return;
  assistant.markUndone(evidenceStepName.value);
}

function openAssistantDetail() {
  const view = job.value || {};
  const last = assistant.lastJobInfo() || {};
  const id = view.jobId || String(last.id || "");
  const kind = String(view.kind || last.kind || "");
  if (id && kind) openDetail(kind, id);
}

function retryPlan() {
  reloadPlan(true);
}

//: 工作区记着的**调试材料**（壳打开时查、调试跑完写入）。材料行与「去调试」读它
const material = computed(() => {
  const d = workspace.state.debug || {};
  const src = String((evidence.value || {}).source || "");
  //: 材料出身：结果体的 `source` 是判据——本机引擎是唯一来源
  const origin = src === "jvm" ? "本机引擎" : "";
  return {
    ready: !!d.jobId,
    jobId: d.jobId || "",
    at: d.at || "",
    text: [origin, d.at ? `抓取于 ${d.at}` : ""].filter(Boolean).join(" · "),
    //: 没有材料时给一句为什么（RunFacts 把它摆成同一行的第一条事实）
    hint: materialUrl.value ? "还没有，先从搜索开始调试" : "还没有，先填书源地址",
  };
});
//: 材料比对用的是**草稿地址**（不是存下来的那份）：调试跑的就是草稿，
//: 所以没保存也能对上——保存不是快验的前提
const materialUrl = computed(() => String(props.form.bookSourceUrl || "").trim());

/** 「从搜索开始调试」（整条链）：运行条上那颗主按钮，**唯一**发起入口。
 *  材料行不再有同义的链接——以前那里还有一颗，两个入口走的是同一个函数。 */
function runChain() {
  return debugRun({ target: "search", query: debugQuery.value });
}

/**
 * 跑一次调试。**原地跑**：跑完留在编辑页，结果通过工作区材料刷到证据面板
 * （壳的 watch 把新任务号写进 `workspace.debug`，证据面板按任务号重取）。
 */
async function debugRun(rerun = null) {
  const entry = rerun || { target: "search", query: debugQuery.value };
  if (!engineReady.value) {
    return ElMessage.warning(engineWarming.value
      ? "正在准备本机引擎，请稍候再调试"
      : "本机引擎还没就绪：先到设置里的「本机引擎」检查环境");
  }
  if (jvmEnvLoading.value || !jvmEnv.value?.ok) {
    const first = (jvmEnv.value?.checks || []).find((item) => !item.ok);
    return ElMessage.warning(first
      ? `${first.name}：${first.hint || "环境自检未通过"}`
      : "正在检查本机引擎环境，请稍候");
  }
  const r = await startRun({ source: props.form, ...entry,
                             draftRevision: workspace.state.draftRevision });
  // 失败/带附注的把人带到对应子页签——这段导航归父件（它同时持页签壳与子页签）
  emit("ran", r);
  return r;
}

function rerunFromStep(stepName) {
  if (stepName === "search") return debugRun();   // 搜索段重跑 = 整链入口
  // 地址可能来自**会话结果**，也可能来自**工作区材料**（刷新后只剩后者）：
  // 判据只有 utils/debugSteps 一份，别在这里挑其中一份
  const url = stepUrlOf(stepName, debugSources.value);
  if (!url) {
    const word = STEP_LABELS[stepName] || stepName;
    return ElMessage.warning(`${word}还没有可用的页面地址：先从搜索开始调试一次`);
  }
  return debugRun({ target: STEP_TARGETS[stepName], query: url });
}

//: 明细弹窗的两个 ref 在本件里（el-dialog 都 teleport，放哪都能开）：
//  在途运行的条挂在父件上，所以开个口子让它按 kind 打开那一个。AI 补全的
//  「再补这 N 个字段」只有从工作台开才有上下文（任务中心看历史补全没有，
//  弹窗里那个按钮也就不出现）。
function openDetail(kind, id) {
  if (!id || !detailDialog.value) return;
  detailDialog.value.open(id);
}

defineExpose({ rerunFromStep, selectRuleStep, openDetail });

onMounted(() => {
  void warmEngine();
  // 重开工作区/换源时清掉上一份源的已结束状态；仍在跑的任务由 resume 挂回
  assistant.resetInactive();
  reloadPlan(true);
  // 刷新/重开时把仍在跑的阶段助手挂回对应步骤（状态在 workspace 级）
  resumeAssistant();
});
</script>

<template>
  <!-- 单根包裹：与本仓其它组件一致；本件不承载自己的样式 -->
  <div class="rule-pane-wrap">
    <!-- 两栏：左改规则，右看证据。**判据在共享件里**——步骤条用 utils/stepStrip，
         列宽与断开阈值在本件的 scoped 样式（`.pane-split`） -->
    <div class="pane-split rule-pane">
      <div class="rule-topbar">
        <div class="rule-topbar__steps">
          <StepStrip :items="ruleStripItems" :current="evidenceStepName"
                     @select="selectRuleStep" />
        </div>
        <div class="rule-topbar__tools">
          <span v-if="engineHint" class="muted run-engine-hint">{{ engineHint }}</span>
          <!-- 起跑点：主按钮 = 「从搜索开始调试」（最常用，点一次就到）；
               右侧箭头展开四项 = App 的 key 语法那四档。主按钮**固定这个文案**，不随选中段变
               （同一位置变含义是踩过的坑）。名字负责指起点，悬停补「会跑到哪」。 -->
          <el-dropdown split-button size="small" trigger="click"
                       :disabled="!canDebug || engineBlocked"
                       @click="runChain" @command="startFrom">
            <span :title="!canDebug ? '先填书源地址，才能开始调试'
              : (engineBlocked ? (engineHint || '正在准备本机引擎') : '从搜索开始调试：起点往后全跑（搜索 → 详情 → 目录 → 正文）')">
              从搜索开始调试
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item v-for="opt in startOptions" :key="opt.step"
                                  :command="opt.step" :disabled="opt.disabled">
                  <span :title="opt.title">{{ opt.label }}</span>
                  <span style="margin-left: 8px; font-size: 12px; color: var(--el-text-color-secondary)">{{ opt.runs }}</span>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>
      <!-- 运行事实：材料（来源 / 时间）+ 层 / 材料来源 / 渲染 / 登录态，合成一行，
           无事实时不摆。原来的「材料」单独一行取消——它和「材料来源」本来就是同一件事 -->
      <RunFacts :page="evidencePage" :run="evidence" :material="material" />
      <div class="pane-split__row">
        <div class="pane-split__main">
          <!-- 步骤操作条：状态 / 唯一主动作 / 过程 / 结果与撤销 -->
          <StageAssistantBar
            :step-label="stepLabel"
            :diagnosis="planLine"
            :action="planView"
            :plan-loading="assistantState.planLoading"
            :plan-error="assistantState.planError"
            :job="job"
            :progress="progress"
            :state="assistantState"
            :changes="resultChanges"
            :undo="undo"
            :busy="running"
            :field-options="fieldOptions"
            @primary="runPrimaryAction"
            @cancel="cancelAssistant"
            @undo="undoAssistantChange"
            @force-apply="forceApplyAssistant"
            @retry-plan="retryPlan"
            @open-detail="openAssistantDetail"
          >
            <template #secondary>
              <el-button v-if="canProbeImages" size="small" :loading="imageProbeLoading"
                         @click="runImageProbe(true)">检查图片地址</el-button>
            </template>
          </StageAssistantBar>
          <!-- 图片请求头探测结果：贴在操作条下方、表单之前，属于本步结果 -->
          <div v-if="pendingHeader" class="rule-header-note">
            <span>图片需要请求头：{{ pendingHeaderText }}</span>
            <el-button size="small" type="primary" :loading="headerApplying" @click="commitPendingHeader">补上图片 Referer</el-button>
            <el-button size="small" @click="pendingHeader = null">忽略</el-button>
          </div>
          <el-form ref="ruleFormRef"
                   :label-width="isMobile ? 'auto' : '96px'"
                   :label-position="isMobile ? 'top' : 'right'" size="small">
            <div v-show="activeRuleTab === 'search'">
              <el-form-item label="搜索 URL">
                <el-input v-model="form.searchUrl" placeholder="/search?q={{key}}" />
              </el-form-item>
              <RuleField v-model="form.ruleSearch.bookList" field="ruleSearch.bookList"
                        label="bookList" placeholder="class.book-list@tag.li" />
              <RuleField v-model="form.ruleSearch.name" field="ruleSearch.name"
                        label="name" placeholder="tag.a@text" />
              <RuleField v-model="form.ruleSearch.bookUrl" field="ruleSearch.bookUrl"
                        label="bookUrl" placeholder="tag.a@href" />
              <RuleField v-model="form.ruleSearch.coverUrl" field="ruleSearch.coverUrl"
                        label="coverUrl" placeholder="tag.img@data-original" />
              <RuleField v-model="form.ruleSearch.author" field="ruleSearch.author"
                        label="作者" placeholder="class.author@text##作者：##" />
              <RuleField v-model="form.ruleSearch.intro" field="ruleSearch.intro"
                        label="简介" placeholder="class.intro@text" />
            </div>
            <div v-show="activeRuleTab === 'detail'">
              <RuleField v-model="form.ruleBookInfo.name" field="ruleBookInfo.name"
                        label="name" placeholder="tag.h1@text" />
              <RuleField v-model="form.ruleBookInfo.coverUrl" field="ruleBookInfo.coverUrl"
                        label="coverUrl" placeholder="class.cover@tag.img@src" />
              <RuleField v-model="form.ruleBookInfo.author" field="ruleBookInfo.author"
                        label="author" placeholder="class.author@text" />
              <RuleField v-model="form.ruleBookInfo.intro" field="ruleBookInfo.intro"
                        label="intro" placeholder="class.intro@text" />
              <RuleField v-model="form.ruleBookInfo.lastChapter" field="ruleBookInfo.lastChapter"
                        label="lastChapter" placeholder="class.last@tag.a@text" />
              <RuleField v-model="form.ruleBookInfo.tocUrl" field="ruleBookInfo.tocUrl"
                        label="tocUrl" placeholder="可选，目录页 URL" />
            </div>
            <div v-show="activeRuleTab === 'toc'">
              <RuleField v-model="form.ruleToc.chapterList" field="ruleToc.chapterList"
                        label="chapterList" placeholder="class.chapter@tag.a" />
              <RuleField v-model="form.ruleToc.chapterName" field="ruleToc.chapterName"
                        label="chapterName" placeholder="tag.a@text" />
              <RuleField v-model="form.ruleToc.chapterUrl" field="ruleToc.chapterUrl"
                        label="chapterUrl" placeholder="tag.a@href" />
              <RuleField v-model="form.ruleToc.nextTocUrl" field="ruleToc.nextTocUrl"
                        label="nextTocUrl" placeholder="class.next@tag.a@href" />
            </div>
            <div v-show="activeRuleTab === 'content'">
              <RuleField v-model="form.ruleContent.content" field="ruleContent.content"
                        label="content" placeholder="id.content@text" />
              <RuleField v-model="form.ruleContent.nextContentUrl" field="ruleContent.nextContentUrl"
                        label="nextContentUrl" placeholder="class.next@tag.a@href" />
              <!-- 恒显示的说明图标：这是**惯例**不是校验（有人合法地要居中），所以不拦保存；
                   只有「漫画源却没选 FULL」时同一个图标变黄——不新增元素，也不静默 -->
              <el-form-item>
                <template #label>
                  <span>imageStyle<el-tooltip placement="top" :content="imageStyleHint">
                    <el-icon class="rule-help" :class="{ 'is-warn': imageStyleNeedsFull }">
                      <QuestionFilled />
                    </el-icon>
                  </el-tooltip></span>
                </template>
                <el-select v-model="form.ruleContent.imageStyle" clearable style="width: 100%">
                  <el-option value="" label="默认" />
                  <el-option value="FULL" label="FULL" />
                  <el-option value="TEXT" label="TEXT" />
                </el-select>
              </el-form-item>
              <!-- Legado 的 `ContentRule` 没有 `webView` 字段（`ContentRule.kt:12-25`），
                   写进去 App 根本不读——一个开了没用的开关比没有更糟。`webView` 是
                   **URL 规则**的选项，写在 URL 后面（如 `url,{"webView":true}`，
                   见 AnalyzeUrl.kt:254）。 -->
              <RuleField v-model="form.ruleContent.webJs" field="ruleContent.webJs"
                        label="webJs" type="textarea" :rows="3"
                        placeholder="页面内执行的 ES5 JS，返回正文内容">
                <div class="muted" style="line-height: 1.5">
                  只在对应的 URL 规则开了 <code>webView</code> 时才生效。
                  要写成 <code>url,{"webView":true}</code> 挂在
                  <code>目录规则</code> 的 <code>chapterUrl</code> 后面。
                  没开的话这段 JS 在 App 里会被静默忽略。
                </div>
              </RuleField>
            </div>
          </el-form>

        </div>

        <!-- 证据（常驻，不再折叠）：右栏是**一个档位行 + 一个视窗**——「结果」档说这一步
             取到了什么，其余档是材料（档位与形状的判据在 utils，见 EvidencePanel）。
             数据是**同一次调试的结果体**（按任务号懒取）；没有材料时这里只说缺什么，
             不去另抓页面。与上次相比的差异只出现在步骤条的芯片上，这里不再复述一遍。 -->
        <aside v-if="evidenceJobId" class="pane-split__aside rule-evidence">
          <div v-if="evidenceRequest" class="rule-request muted">
            本次请求：{{ evidenceRequest.method }} {{ evidenceRequest.url }}
            <span v-if="evidenceRequest.charset"> · {{ evidenceRequest.charset }}</span>
            <span v-if="evidenceRequest.web_view"> · webView</span>
            <template v-if="evidenceRequest.body"><br />body：{{ evidenceRequest.body }}</template>
            <template v-if="evidenceRequestHeaders"><br />headers：{{ evidenceRequestHeaders }}</template>
          </div>
          <EvidencePanel
            ref="evidenceRef"
            :step="evidenceStep"
            :page="evidencePage"
            :network="(evidence && evidence.network) || []"
            :job-id="evidenceJobId"
            :loading="evidenceLoading"
            :error="evidenceError"
          />
        </aside>
      </div>
    </div>

    <!-- 明细弹窗只有一个：body 按 kind 分叉（el-dialog 会 teleport，挂在本件里即可） -->
    <TaskDetailDialog ref="detailDialog" />
  </div>
</template>

<style scoped>
/* 规则页签：两栏（左改规则、右看证据）。列宽与断开阈值在这一组里——容器宽度，不是
   窗口宽度：窄于 1040px 右栏只剩两百来像素，读不动 */
.pane-split { container-type: inline-size; }
.pane-split__row { display: flex; gap: 14px; align-items: stretch; }
.pane-split__main { flex: 1 1 420px; min-width: 0; }
.pane-split__aside { flex: 0 0 40%; min-width: 0; }
@container (max-width: 1040px) {
  .pane-split__row { display: block; }
  .pane-split__aside { margin-top: 10px; }
}
.rule-pane {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.rule-evidence {
  padding: 10px;
  background: var(--app-surface);
  border: 1px solid var(--app-border-light);
  border-radius: 6px;
}
.rule-request {
  margin: 0 0 8px;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}
/* 顶栏：步骤状态与整链调试入口同一行，不再分置页面底部 */
.rule-topbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}
.rule-topbar__steps { flex: 1 1 320px; min-width: 0; }
.rule-topbar__tools {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-left: auto;
}
/* 字段标签旁的说明图标：恒显示（说明是常态，警告是例外），黄=漫画源未选 FULL */
.rule-help {
  margin-left: 4px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
  cursor: help;
  vertical-align: -2px;
}
.rule-help.is-warn {
  color: var(--el-color-warning);
}
.rule-header-note { display: flex; align-items: center; gap: var(--app-space-2); margin: 0 0 var(--app-space-2); }
</style>
