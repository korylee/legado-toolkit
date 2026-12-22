<!-- 书源编辑视图：工作区「编辑」模式下的完整表单。只管编辑，不管保存——
     保存/另存/脏跟踪都在壳顶栏（SourceWorkspaceDrawer），本组件的每次改动
     经 commitDraft 即时写进 workspace 草稿。 -->
<script setup>
import { ref, computed, watch, nextTick, onMounted, inject } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
    canonicalTag,
    isQualityTag,
    isStatusTag,
    mergeGroup,
    splitSystemUser,
    statusTags,
    tagOfType,
} from "../utils/tags";
import { useMobile } from "../composables/useMobile";
import SourceFields from "./SourceFields.vue";
import GenerateSourcePanel from "./GenerateSourcePanel.vue";
// 规则页签（步骤条 + 左改规则 / 右看证据）已抽成独立件
import RuleWorkbench from "./RuleWorkbench.vue";
// 步骤名 → 中文的**唯一**一份（规则页签共用），别再在本组件里写第二份
import { STEP_LABELS } from "../utils/steps";
// 调试会话（ux-debug-session 第二期）。key 的拼装在后端 core/debug_keys，
// 前端只发 target + query
import { useDebugSession } from "../composables/useDebugSession";
// 生成后验证的新鲜度判定（strengthen-src）：分步过期判据的唯一一份
import {
    ensureRuleSteps,
    snapshotRuleGroups,
    staleVerifySteps as computeStaleSteps,
} from "../utils/verifyFreshness";
import {
    firstNextDebugAction,
    nextDebugAction,
} from "../utils/debugNextAction";
// 「这一步上次跑到哪」的唯一来源：会话结果 → 工作区材料（刷新后只剩后者）
import { mergedSteps } from "../utils/debugSteps";
// 三态圆点/徽章：与规则页签步骤条同一份判据（本组件只补「旧结果无 verdict」的兜底）
import { dotClass, verdictTagType } from "../utils/stepStrip";
// 运行条那一行字（相位码 → 中文）：与批量校验共用同一份
import { debugRunState } from "../utils/debugRun";
import { SOURCE_WORKSPACE_KEY } from "../composables/useSourceWorkspace";
// 一轮 AI 补全的在途状态（模块级单例）：运行条要能看见它、也能开它的明细
import { useStageAssistant } from "../composables/useStageAssistant";
// 壳顶 alert 的三档都读这一份观测（取数还是那条流，本件只认任务行）
import { useJobs } from "../composables/useJobs";
import { getJobDetail } from "../api/jobs";
import { jobStatusText } from "../utils/statusCatalog.js";
import { cancelJobWithConfirm } from "../composables/useJobCancel";

const workspace = inject(SOURCE_WORKSPACE_KEY);
if (!workspace)
    throw new Error("SourceEditDialog must be mounted under MainLayout");
const isMobile = useMobile();

const {
    result: testResult,
    query: debugQuery,
    setResult,
    resetDebugState,
    //: 在途运行的四项：运行条要能说清在等什么、能不能取消、去哪看明细
    running,
    elapsedMs,
    runStatus,
    cancelRun,
    runId,
    //: 刷新后把**还在跑**的那次调试重新挂上（否则一次刷新就等于「那次调试消失了」）
    resumeRunning,
} = useDebugSession();

//: 重跑与定位要用的「上次结果」有两份：会话里刚跑完的那份（字段最全）、工作区记着的
//: 最近一次材料（壳从 last-debug 查回，刷新后仍在）。**合并判据只在 utils/debugSteps
//: 一处**——这里各自挑一份的话，就是「明明有材料却说没有」那个误导的来源。
const debugSources = computed(() => ({
    result: testResult.value,
    material: workspace.state.debug,
}));

//: 运行条那一行字：相位码与事实来自后端，词在 `utils/debugRun`（与批量校验共用同一份）
const runLine = computed(() => debugRunState(runStatus.value, elapsedMs.value));

//: AI 补全/自动修复在跑：那一轮只有一个事实（在跑），逐字段的四态在规则页签的过程条上
const assistant = useStageAssistant();
const activeAssistant = computed(() => assistant.activeJob());
const aiRunning = computed(() => activeAssistant.value.running);
const aiRunningText = computed(() => {
    const kind = activeAssistant.value.kind;
    if (kind === "repair") return "自动修复执行中";
    return "AI 补全执行中";
});
function cancelAiRun() {
    return assistant.cancelActive();
}

// —— 壳顶 alert：三档异步任务**同一条路子**（在途一行字 + 明细 + 取消；终态保留「明细」）——
//
// 为什么终态不消失：弹窗是模态，关掉就没了；alert 到终态也消失的话，「再呼出明细」
// 就没有落点（首页那条在跑条→结果条的两态就是这个模式）。
const { jobById } = useJobs();
//: AI 生成这次的任务号（本抽屉内发起才算「在跑」；历史任务去任务中心看）
const genJobId = ref("");
//: 最近一次结束的运行：{kind, id, status, elapsed_ms}——alert 的终态一行读它
const lastRun = ref(null);
const generating = computed(() => !!genJobId.value);
const anyRunning = computed(
    () => running.value || aiRunning.value || generating.value,
);
const stripVisible = computed(() => anyRunning.value || !!lastRun.value);

function fmtCost(ms) {
    const s = Math.round((Number(ms) || 0) / 1000);
    if (!s) return "";
    return s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s} 秒`;
}

//: 生成的在途那句只读任务行既有字段（相位=当前段、elapsed_ms=已等），不在这里数事件
const genRunText = computed(() => {
    const r = (genJobId.value && jobById(genJobId.value)) || {};
    const sec = Math.floor((Number(r.elapsed_ms) || 0) / 1000);
    const stage = r.phase ? STEP_LABELS[r.phase] || r.phase : "";
    return stage
        ? `AI 生成 · ${stage} · 已等 ${sec} 秒`
        : `AI 生成执行中${sec ? `，已等 ${sec} 秒` : ""}`;
});

const stripText = computed(() => {
    if (running.value) return runLine.value.text;
    if (aiRunning.value) return aiRunningText.value;
    if (generating.value) return genRunText.value;
    const l = lastRun.value || {};
    const word = jobStatusText(l.status) || "已结束";
    const spent = fmtCost(l.elapsed_ms);
    return word + (spent ? ` · 用时 ${spent}` : "");
});

/** 当前（或最近一次）运行的明细指向哪一个任务。 */
function currentDetailTarget() {
    if (running.value) return ["jvm_debug", String(runId.value || "")];
    if (aiRunning.value) {
        const active = activeAssistant.value;
        return [String(active.kind || ""), String(active.jobId || "")];
    }
    if (generating.value) return ["generate_source", genJobId.value];
    const l = lastRun.value || {};
    return [l.kind, l.id];
}

//: 有任务号才给「明细」（硬给一个点了不动的按钮是假线索）
const canOpenDetail = computed(() => !!currentDetailTarget()[1]);

function openRunningDetail() {
    const [k, id] = currentDetailTarget();
    if (!id || !workbenchRef.value) return undefined;
    return workbenchRef.value.openDetail(k, id);
}

function cancelGenerate() {
    return cancelJobWithConfirm(genJobId.value, "generate_source");
}

//: 弹窗只有一个（TaskDetailDialog），挂在规则页签那一件里（P4 抽件时带走的），
//: 这里统一按 kind 交给它开
function openDetailNow(kind, id) {
    if (!id || !workbenchRef.value) return;
    workbenchRef.value.openDetail(kind, String(id));
}

// 发起即自动弹：三档都把「拿到的那个任务号」变成弹窗。刷新后重挂的在跑任务
// 同样命中（重挂会置这两个 ref），符合「跑着的东西必须看得见」。
watch([running, runId], ([on, id]) => {
    if (on && id) openDetailNow("jvm_debug", id);
});

function onGenStarted(id) {
    genJobId.value = String(id || "");
    if (genJobId.value) openDetailNow("generate_source", genJobId.value);
}

function onGenFinished(payload) {
    genJobId.value = "";
    lastRun.value = {
        kind: "generate_source",
        id: String((payload && payload.job_id) || ""),
        status: String((payload && payload.status) || ""),
        elapsed_ms: Number((payload && payload.elapsed_ms) || 0),
    };
}

// 调试与 AI 补全的终态由各自的 watch 收：详情取一次，只为那行「已结束 · 用时」
async function snapshotTerminal(kind, id) {
    try {
        const d = await getJobDetail(id);
        lastRun.value = {
            kind,
            id: String(id),
            status: String(d.status || ""),
            elapsed_ms: Number(d.elapsed_ms) || 0,
        };
    } catch (e) {
        lastRun.value = { kind, id: String(id), status: "", elapsed_ms: 0 };
    }
}
watch(running, (v, old) => {
    if (!old || v) return;
    if (runId.value) void snapshotTerminal("jvm_debug", runId.value);
});
watch(aiRunning, (v, old) => {
    if (old && !v) {
        const last = assistant.lastJobInfo() || {};
        const id = String(last.id || "");
        const kind = String(last.kind || "");
        if (id && kind) void snapshotTerminal(kind, id);
    }
});

/** 字段写入的唯一入口：规则页签拿它当 `updateField`（AI 建议值与 AI 补全落框都走这里） */
function setPath(path, value) {
    const [group, key] = String(path || "").split(".");
    if (!group) return;
    // 顶层标量（如 header）没有 `.key`：直接替换这个键；规则组仍走整对象替换
    if (!key) {
        form.value = { ...form.value, [group]: value };
        return;
    }
    // 整对象替换（不是就地改）：watch(form) 才认得出这次改动并落草稿
    form.value = {
        ...form.value,
        [group]: { ...(form.value[group] || {}), [key]: value },
    };
}

/** 助手结果回填草稿的唯一入口：修订号冲突保护 + workspace 记录撤销/高亮。 */
function applyAssistantResult(payload = {}) {
    const { source, changes = [], step = "", label = "", kind = "",
            baseRevision = null, force = false } = payload;
    if (!source || typeof source !== "object") {
        return { applied: false, reason: "结果里没有可回填的源" };
    }
    if (!force && baseRevision != null
        && workspace.state.draftRevision !== baseRevision) {
        return {
            applied: false,
            conflict: true,
            reason: "草稿在任务期间已有新改动，结果未自动回填",
        };
    }
    const before = clone(form.value);
    const src = clone(source);
    form.value = { ...blank(), ...src };
    const parsed = splitSystemUser(form.value.bookSourceGroup || "");
    systemTags.value = parsed.system;
    manualStatus.value = workspace.state.statusLocked
        ? parsed.system.find((t) => isStatusTag(t)) || ""
        : "";
    syncRawFromForm();
    commitDraft();
    workspace.recordAssistantChange({
        beforeSource: before,
        afterSource: form.value,
        changes,
        step,
        label,
        kind,
    });
    return { applied: true };
}

/** 撤销最近一次助手改动（只在当前编辑会话内有效）。 */
function undoAssistant() {
    const undo = workspace.state.assistantUndo;
    if (!undo) return false;
    const src = clone(undo.beforeSource || {});
    form.value = { ...blank(), ...src };
    const parsed = splitSystemUser(form.value.bookSourceGroup || "");
    systemTags.value = parsed.system;
    manualStatus.value = workspace.state.statusLocked
        ? parsed.system.find((t) => isStatusTag(t)) || ""
        : "";
    syncRawFromForm();
    commitDraft();
    workspace.clearAssistantChange();
    return true;
}

const systemTags = ref([]);
const manualStatus = ref("");
// 锁定状态归 workspace（它是保存参数），这里的 watch 只维护 manualStatus 显示态
const statusLocked = computed({
    get: () => workspace.state.statusLocked,
    set: (v) => workspace.setStatusLocked(v),
});
//: 用户标签清单归 workspace：保存动作在壳顶栏，标签必须跟草稿是同一份
const userTags = computed(() => workspace.state.userTags);
//: 新建 / 另存时源地址可填（写新地址）；编辑已存源时地址即主键，不许改
const isNew = computed(
    () => workspace.state.saveAsMode || !workspace.state.savedUrl,
);
//: 「真正的新建」。快速生成是**整份替换表单**的入口——另存模式下点它会把
//: 正在另存的那份规则冲掉，所以它只属于真新建（地址输入框可否改仍看 isNew）
const isFresh = computed(
    () => !workspace.state.savedUrl && !workspace.state.saveAsMode,
);

const quickVerify = ref(null);
//: 这份结论是**谁给的**（结果来源）：结果体的 `source` 是唯一判据。
//: 只认本机引擎；认不出就只说那句解释，不编第三个词
const quickVerifyFrom = computed(() => {
    const src = String((quickVerify.value || {}).source || "");
    if (src === "jvm") return { tag: "本机引擎", type: "primary" };
    return { tag: "", type: "info" };
});
//: 一键生成那次验证的失败原因（结果体里的 `error`；与「规则没通过」是两件事）
const quickVerifyError = computed(() =>
    String((quickVerify.value || {}).error || ""),
);

//: strengthen-src：生成后验证是「生成时那一版规则」的结论——改完规则要重验才作数。
//: 快照与分步过期判据都在 utils/verifyFreshness（唯一一份，有 node 测试钉着）；
//: 没改的步骤结论继续可用（分步粒度：只有规则真改过的那一步才标过期）。
const verifyRuleSnapshot = ref(null); // {ruleSearch: json, ...} 验证时刻的规则
const refreshedSteps = ref(new Set()); // 点过「单步调试」、拿到新结论的步骤

async function captureVerifyRuleSnapshot() {
    // 映射（规则组→步骤）从后端下发（唯一一份在 core/verify.py）；没拿到就不定格
    // 快照——staleVerifySteps 对 null 不标过期，同「没有快照」语义，绝不猜一份本地映射
    try {
        await ensureRuleSteps();
    } catch (e) {
        console.error(
            "[verifyFreshness] 规则组映射加载失败，本次不做过期判定:",
            e,
        );
        return;
    }
    verifyRuleSnapshot.value = snapshotRuleGroups(form.value);
}

const staleVerifySteps = computed(() =>
    computeStaleSteps(verifyRuleSnapshot.value, form.value, [
        ...refreshedSteps.value,
    ]),
);

/** 规则页签那一份实例：重跑某一步、按步名定位子页签都走它的判据（不在这里抄第二份）。
 *  el-tab-pane 默认不懒渲染，父件一挂它就存在；只有点击才会用到，不担心时序 */
const workbenchRef = ref(null);

function rerunStaleStep(stepName) {
    // 规则页签里马上会出现这一步的新结论（成功或失败都如实显示），
    // 验证条上的过期标记随之撤下
    const next = new Set(refreshedSteps.value);
    next.add(stepName);
    refreshedSteps.value = next;
    return workbenchRef.value && workbenchRef.value.rerunFromStep(stepName);
}

const activeTab = ref("quick");
const activeRuleTab = ref("search");
const extActive = ref(["request"]);

const rawJsonText = ref("");
const rawJsonError = ref("");
let rawDirty = false; // 用户是否手改过「原始 JSON」文本域

function blank() {
    return {
        bookSourceName: "",
        bookSourceUrl: "",
        bookSourceType: 0,
        bookSourceGroup: "",
        bookSourceComment: "",
        enabled: true,
        enabledExplore: true,
        charset: "",
        customOrder: 0,
        weight: 0,
        searchUrl: "",
        header: "",
        loginUrl: "",
        loginCheckJs: "",
        jsLib: "",
        concurrentRate: 1,
        customButton: false,
        eventListener: false,
        variableComment: "",
        exploreUrl: "",
        ruleExplore: {},
        ruleSearch: {
            bookList: "",
            name: "",
            bookUrl: "",
            coverUrl: "",
            author: "",
            intro: "",
        },
        ruleBookInfo: {
            name: "",
            coverUrl: "",
            author: "",
            intro: "",
            lastChapter: "",
            tocUrl: "",
        },
        ruleToc: {
            chapterList: "",
            chapterName: "",
            chapterUrl: "",
            nextTocUrl: "",
        },
        ruleContent: {
            content: "",
            nextContentUrl: "",
            imageStyle: "",
            webJs: "",
        },
    };
}
const form = ref(blank());

function clone(value) {
    return value == null ? value : JSON.parse(JSON.stringify(value));
}

//: 当前表单写回 workspace 草稿。group 在这里合成（类型 + 健康状态 + 质量标签 +
//: 用户标签），壳顶栏保存时拿到的就是完整的一份。updateDraft 对内容做等值判断，
//: 深度 watch 的重复触发到这里是无害空操作
function commitDraft() {
    form.value.bookSourceGroup = mergeGroup(
        displaySystemTags.value,
        userTags.value,
    );
    workspace.updateDraft(form.value);
}

/** 源当前的健康状态标签（未锁定时就是校验结果给的）。 */
const currentStatus = computed(
    () => systemTags.value.find((t) => isStatusTag(t)) || "",
);

/** 质量标签（如「规则不完整」）：由当前源规则配置推导，用户不能手动编辑。 */
const qualityTags = computed(() =>
    systemTags.value.filter((t) => isQualityTag(t)),
);

// 写回 group 的完整系统标签：类型 + 健康状态 + 质量。
// 界面上三者分散在各自的控件里，不把这串整个渲染成 chips——那会让类型和
// 健康状态各出现两遍。
const displaySystemTags = computed(() => {
    if (!systemTags.value.length && isNew.value) return [];
    // 4 之类的脏值在 Legado 里没有对应类型名，留空并被 filter 丢掉
    const typeTag = tagOfType(form.value.bookSourceType);
    const status = manualStatus.value || currentStatus.value;
    return [typeTag, status, ...qualityTags.value].filter(Boolean);
});

// 锁定时默认锁在当前状态上，省得再选一次；关掉即交回校验结果。
// 播种窗口内不动：manualStatus 由 seedFrom 按 workspace 的锁定态落好
watch(statusLocked, (on) => {
    if (seeding || draftMismatched()) return;
    manualStatus.value = on ? currentStatus.value : "";
    commitDraft();
});

// 用户标签改动同步进草稿（group 要跟着重新合成）；播种窗口内由基线覆盖
watch(userTags, () => {
    if (seeding || draftMismatched()) return;
    commitDraft();
});

function onUserTagsInput(list) {
    // 输入别名立即归一（如「精品排版」→「精排」），别等保存后被后端改名——
    // 那时用户会以为标签被动了手脚。canonicalTag 幂等
    const source = list || [];
    const fixed = source.map((t) => canonicalTag(t));
    const renamed = source.filter((t, i) => fixed[i] !== t);
    workspace.setUserTags(fixed);
    if (renamed.length) {
        ElMessage.info(
            "标签已归一：" +
                renamed.map((t) => `${t} → ${canonicalTag(t)}`).join("，"),
        );
    }
}

function filled(name) {
    const f = form.value;
    if (name === "basic") return true;
    if (name === "search")
        return !!(f.searchUrl || (f.ruleSearch && f.ruleSearch.bookList));
    if (name === "detail")
        return !!(
            f.ruleBookInfo && Object.values(f.ruleBookInfo).some(Boolean)
        );
    if (name === "toc") return !!(f.ruleToc && f.ruleToc.chapterList);
    if (name === "content")
        return !!(
            f.ruleContent &&
            (f.ruleContent.content || f.ruleContent.webJs)
        );
    if (name === "request")
        return !!(f.header || f.loginUrl || f.loginCheckJs || f.jsLib);
    if (name === "discover")
        return !!(
            f.exploreUrl ||
            (f.ruleExplore && Object.keys(f.ruleExplore).length)
        );
    if (name === "interaction")
        return !!(f.customButton || f.eventListener || f.variableComment);
    if (name === "raw") return !!rawJsonText.value;
    return false;
}

function syncRawFromForm() {
    rawJsonText.value = JSON.stringify(form.value, null, 2);
    rawJsonError.value = "";
    // 文本域已被整份重写成表单内容，不再算「手改过」。
    // 不复位的话这份状态会跨「关闭→再打开」残留：下次打开时黄色提示条会无故出现，
    // 且 watch(form) 会一直拒绝刷新快照
    rawDirty = false;
}

//: 外部替换了草稿（壳加载完成 / 保存后的规范化回写 / 另存取消还原）→ 重新播种。
//: 自己写进去的内容（commitDraft → updateDraft → state.source 换引用）形态一致，
//: 被等值判断拦住，不会触发多余的播种
watch(
    () => workspace.state.source,
    (next) => {
        const seeded = JSON.stringify({ ...blank(), ...clone(next || {}) });
        if (seeded === JSON.stringify(form.value)) return;
        seedFrom(next);
    },
);

//: 播种窗口：seedFrom 及同一轮 flush 里的关联 watch（表单深度、用户标签、锁定）
//: 都不该算作用户修改——壳加载完成后编辑器才补种是常态，把规范化的表单当成
//: 「有未保存修改」会让守卫凭空拦人
let seeding = false;

//: 表单与草稿是否脱节：外部（壳加载 / 保存回写 / 另存还原）刚替换了
//  workspace.state.source，而镜像 watch 还没把新内容播种进表单。这个窗口里
//  一律不回写草稿——回写的会是旧表单
function draftMismatched() {
    return (
        JSON.stringify({
            ...blank(),
            ...clone(workspace.state.source || {}),
        }) !== JSON.stringify(form.value)
    );
}

function seedFrom(next) {
    seeding = true;
    form.value = { ...blank(), ...clone(next || {}) };
    const parsed = splitSystemUser(form.value.bookSourceGroup || "");
    systemTags.value = parsed.system;
    manualStatus.value = workspace.state.statusLocked
        ? parsed.system.find((t) => isStatusTag(t)) || ""
        : "";
    // 只在空表单（刚打开）时重置子页签落点；保存后的回写、另存取消的还原
    // 都不该把用户正在看的页签掰走
    const fresh =
        !String(form.value.bookSourceName || "").trim() &&
        !String(form.value.bookSourceUrl || "").trim();
    if (fresh) {
        activeRuleTab.value = "search";
        extActive.value = ["request"];
    }
    // 落点页签必须**落在存在的 pane 上**：编辑器常先于壳的详情加载挂载，
    // 那时 savedUrl 还是空、快速生成页签还在；加载完成 isNew 翻假，
    // 若 activeTab 停在 quick 上就会指着一片空白
    const panes = ["basic", "rules", "ext", "raw"];
    if (isFresh.value) panes.unshift("quick");
    if (!panes.includes(activeTab.value)) {
        activeTab.value = isFresh.value ? "quick" : "basic";
    }
    syncRawFromForm();
    // 把播种后的表单（补齐了 blank 默认值、group 重新合成）定为干净基线：
    // updateDraft 的等值比较认 JSON 字符串，外部原文与规范化表单必然不同，
    // 不落基线的话每次打开都会被误判成「有未保存修改」
    commitDraft();
    workspace.settleDraft();
    nextTick(() => {
        seeding = false;
    });
}

onMounted(() => {
    seedFrom(workspace.state.source);
    // 刷新/重开时把**还在跑**的那次调试重新挂上：观测登记在进程内存里，
    // 不重挂就等于「那次运行从界面上消失了」（工作台同一条纪律）。
    // AI 补全那一轮的重挂在规则页签里（它的结果落进的是规则表单）
    void resumeRunning();
});

function applyRawJson() {
    try {
        const obj = JSON.parse(rawJsonText.value || "{}");
        if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
            throw new Error("必须是 JSON 对象");
        }
        const apply = () => {
            form.value = { ...blank(), ...obj };
            const parsed = splitSystemUser(form.value.bookSourceGroup || "");
            systemTags.value = parsed.system;
            manualStatus.value = "";
            workspace.setStatusLocked(false); // 原始 JSON 不说锁定与否，按「自动」处理
            workspace.setUserTags(parsed.user);
            rawJsonError.value = "";
            rawDirty = false; // 已应用到表单，文本域与表单一致了
            ElMessage.success("已应用到表单");
            commitDraft();
        };
        // 手改过就确认一次：这一步会整份替换表单，不可撤销
        if (rawDirty) {
            ElMessageBox.confirm(
                "将用这段 JSON 整份替换当前表单，确定吗？",
                "应用到表单",
                {
                    type: "warning",
                    confirmButtonText: "替换",
                    cancelButtonText: "取消",
                },
            )
                .then(apply)
                .catch(() => {});
            return;
        }
        apply();
    } catch (e) {
        rawJsonError.value = e.message;
        ElMessage.error("JSON 解析失败：" + e.message);
    }
}

//: 快速生成的结果存在 SQLite 里，可能是改动前产生的旧结果（无 verdict）：
//: 兜底按 `ok` 补一个，再交给共享判据（`stepStrip`）。不兜的话旧结果的失败步会变绿。
function legacyVerdict(s) {
    return String(s.verdict || (s.ok ? "pass" : "fail"));
}

// 单步 → 圆点级别。判据（fail → unknown → has_notes）在 `stepStrip.dotClass`
function stepDot(s) {
    return dotClass({ ...s, verdict: legacyVerdict(s) });
}
const DOT_RANK = { err: 3, warn: 2, unknown: 1, ok: 0 };
// 取最 alarming 的一档。**无状态（""）与 ok 都不参与**，全无状态时返回 ""
function worstDot(steps) {
    let worst = "";
    for (const s of steps || []) {
        const d = stepDot(s);
        if (worst === "" || DOT_RANK[d] > DOT_RANK[worst]) worst = d;
    }
    return worst;
}

function tabDot(name) {
    if (name === "quick") {
        const steps = (quickVerify.value && quickVerify.value.steps) || [];
        return steps.length ? worstDot(steps) : "";
    }
    if (name === "basic") {
        // 名称与源地址是保存的前置条件（壳顶栏 save()），两者齐全才算填好
        const filledBasic =
            String(form.value.bookSourceName || "").trim() &&
            String(form.value.bookSourceUrl || "").trim();
        return filledBasic ? "ok" : "err";
    }
    if (name === "rules") {
        const steps = mergedSteps(debugSources.value);
        const dot = worstDot(steps);
        if (dot) return dot;
        return ["search", "detail", "toc", "content"].every(filled)
            ? "ok"
            : "warn";
    }
    if (name === "ext") {
        return ["request", "discover", "interaction"].some(filled) ? "ok" : "";
    }
    if (name === "raw") return rawJsonText.value ? "ok" : "";
    return "";
}

/** 页签圆点是什么意思：原生 title，悬停即说清（免得被当成「未保存」） */
function tabDotHint(name) {
    if (name === "quick") return "生成后验证的结论：绿=通过，黄=有疑点，红=有失败，灰=未验证";
    if (name === "basic") return "必填项（源名称 / 源地址）是否齐全";
    if (name === "rules") return "四步校验结论：绿=通过，黄=有疑点，红=有失败，灰=未跑/无法判定";
    if (name === "ext") return "扩展配置是否有内容";
    if (name === "raw") return "原始 JSON 是否有内容";
    return "";
}

// 三态徽章：fail 红 / unknown 灰 / pass 且有附注 黄 / 纯 pass 绿（同 `stepStrip`）
function tagTypeOf(step) {
    return verdictTagType(legacyVerdict(step), !!step.has_notes);
}

// 整体汇总。**三态，不是二态**——只有「全部通过 / 未全部通过」会把
// `unknown`（我们的工具回放不了）算进「未通过」而误报：仅发现模式下
// search 步是预期内的 skip（unknown），每个真实执行的步都通过。
function testSummary(steps) {
    const list = steps || [];
    if (!list.length) return { level: "none", text: "" };
    const failed = list.some(
        (s) => s.verdict === "fail" || (!s.verdict && s.ok === false),
    ); // 旧结果（无 verdict）兜底
    if (failed) return { level: "fail", text: "未通过" };
    if (list.some((s) => s.verdict === "unknown")) {
        return { level: "unknown", text: "部分无法判定" };
    }
    return { level: "pass", text: "全部通过" };
}
// 只有真的 fail 才提示「去改规则」——unknown 是工具的能力边界，改规则没用
function summaryHint(summary) {
    if (summary.level === "fail") return "，先查看失败步骤的诊断。";
    if (summary.level === "unknown") return "，有步骤需要进一步调试。";
    return "";
}

function quickStepAction(step) {
    return nextDebugAction(step, {
        channel: String((quickVerify.value || {}).source || ""),
        stale: staleVerifySteps.value.has(step.name),
    });
}

const quickNextAction = computed(() =>
    firstNextDebugAction((quickVerify.value || {}).steps || [], {
        channel: String((quickVerify.value || {}).source || ""),
    }),
);

function openQuickStepAction(step) {
    const action = quickStepAction(step);
    if (!action) return;
    if (action.kind === "rerun") return rerunStaleStep(step.name);
    // 这类动作给的是「去看已有证据」：切到规则页签的那一步（跑不跑由运行条决定）。
    // 步骤名 → 子页签的映射只有规则页签那份（EVIDENCE_STEP），不在这里再写一套
    activeTab.value = "rules";
    if (workbenchRef.value) workbenchRef.value.selectRuleStep(step.name);
    return undefined;
}

function expandTestFailures(res) {
    if (!res || !Array.isArray(res.steps)) return;
    // 失败和有附注的都要把人带到对应页签——附注是「通过了但有疑点」，
    // 不引导过去的话用户根本不会看到
    const interesting = res.steps.filter(
        (s) => s.verdict === "fail" || s.has_notes,
    );
    if (!interesting.length) return;
    // 步骤名 → 子页签的映射只有规则页签那份（EVIDENCE_STEP），这里交给它反查
    const first = interesting.find((s) =>
        ["search", "bookUrl", "toc", "content"].includes(String(s.name)));
    if (!first) return;
    activeTab.value = "rules";
    if (workbenchRef.value) workbenchRef.value.selectRuleStep(first.name);
}

// 规则一改，上一轮试跑结论就作废了。不标过期的话，用户改了规则
// 还看到绿色的「全部通过」，会据此保存——这正是本次要消除的误导。
// 播种（seedFrom）触发的这轮变化不算用户修改。draftMismatched 守卫**不放在这里**：
// 本 watch 触发的那一刻表单必然带着用户新输入，与草稿必然不同，挂了它等于拦死全部编辑
watch(
    form,
    () => {
        if (seeding) return;
        commitDraft();
        // 用户没动过文本域时保持快照新鲜——否则「应用到表单」会把表单改动全部回滚
        if (!rawDirty) rawJsonText.value = JSON.stringify(form.value, null, 2);
    },
    { deep: true },
);

//: 「配了发现，但不想让它在 App 里出现」。
//
// `enabledExplore` 由配置推导，这里只表达「配了但想隐藏」这一个例外，默认跟随
// 配置；清洗在壳顶栏保存时做（utils/sourceSave，唯一一份）
const hideExplore = computed({
    get: () => !form.value.enabledExplore,
    set: (v) => {
        form.value.enabledExplore = !v;
    },
});

const hasExploreConfig = computed(
    () =>
        !!(
            String(form.value.exploreUrl || "").trim() ||
            Object.keys(form.value.ruleExplore || {}).length
        ),
);

/**
 * 四段跑完后把结果交给表单。
 *
 * **没跑通也照常填**：`passed=false` 时源里已经有通过那几段的规则——那是真实有效的
 * 成果，用户手动补最后一段比重来一次省事。前提是**看得出这是半成品**：面板上已经
 * 写着「停在：…」「没跑到的段：…」，这里再用一条提示确认一遍（不是重复，是那份
 * 面板会随对话框关闭而消失，表单却留着）。
 */
function onGenerated(result) {
    if (!result || !result.source) {
        ElMessage.error("生成没有产出源");
        return;
    }
    if (!result.passed) {
        ElMessage.warning(
            "只生成了能跑通的那几段：" + (result.stop_reason || "有一段没过"),
        );
    }
    void applyGenerated(result);
}

async function applyGenerated(result) {
    const src = result.source || {};
    form.value = { ...blank(), ...src };
    const parsed = splitSystemUser(src.bookSourceGroup || "");
    systemTags.value = parsed.system;
    manualStatus.value = "";
    workspace.setStatusLocked(false);
    workspace.setUserTags(parsed.user);
    quickVerify.value = result.verify || null;
    captureVerifyRuleSnapshot(); // 验证是「这一版规则」的结论，快照定格
    refreshedSteps.value = new Set();
    // 自动生成得到的是草稿。生成时的 JVM 验证直接作为规则页签的首屏证据，
    // 不再让用户再点一次；没有可用步骤时才补跑一次本机调试。
    const generatedVerify =
        result.verify &&
        Array.isArray(result.verify.steps) &&
        result.verify.steps.length
            ? result.verify
            : null;
    resetDebugState();
    commitDraft(); // 先落草稿：首屏证据对应的版次就是当前草稿
    if (generatedVerify)
        setResult(generatedVerify, workspace.state.draftRevision);
    debugQuery.value = String(result.keyword || "").trim();
    expandTestFailures(result.verify || null);
    // **不再自动跳到规则页签**：AI 生成的四段已由引擎逐段验收（`segment_usable`），
    // 不像旧链路那样要靠规则页签去确认。跳过去反而把结果挡住——跑完留在原地，
    // 明细都在自动弹出的窗口里；想补其余字段时自己切页签（步骤条就在顶上）。
    commitDraft();
    ElMessage.success("已生成源，规则已填入表单");
}
</script>

<template>
    <div class="source-editor">
        <!-- 在途运行**全局可见**：三档异步任务（调试 / AI 补全 / AI 生成）共用这一条——
         在跑说在等什么 + 明细 + 取消；**跑完保留**（状态 + 用时 + 明细）。
         弹窗是模态，关掉之后这条就是唯一的常驻再呼出入口（与首页的在跑条→结果条同一个模式）。
         发起动作仍留在有上下文的页签里。 -->
        <div v-if="stripVisible" class="run-strip">
            <span>{{ stripText }}</span>
            <span class="grow"></span>
            <el-button v-if="canOpenDetail" size="small" @click="openRunningDetail"
                >明细</el-button
            >
            <el-button v-if="running" size="small" @click="cancelRun"
                >取消等待</el-button
            >
            <el-button v-else-if="aiRunning" size="small" @click="cancelAiRun"
                >取消</el-button
            >
            <el-button
                v-else-if="generating"
                size="small"
                @click="cancelGenerate"
                >取消</el-button
            >
        </div>
        <!-- 页签横排在顶上（与原型一致）：竖排页签会吃掉一百多像素，规则页签的两栏就摆不下了 -->
        <el-tabs v-model="activeTab" tab-position="top" class="source-tabs">
            <!-- 快速生成是「整份替换表单」的入口：只在新建 / 另存时出现，
           编辑已存源时替换整份规则既危险也无从撤销 -->
            <el-tab-pane v-if="isFresh" name="quick">
                <template #label>
                    <span class="tab-label" :title="tabDotHint('quick')"
                        >AI 生成<i class="dot" :class="tabDot('quick')"></i
                    ></span>
                </template>
                <GenerateSourcePanel
                    @started="onGenStarted"
                    @finished="onGenFinished"
                    @generated="onGenerated"
                />
                <div v-if="quickVerify" class="quick-verify">
                    <!-- **谁给的结论要标出来**：十-5 之后这里默认是本机引擎（同一段 App 代码），
               与规则页签的结果用的是同一套三态视觉，不标就分不清哪份是什么 -->
                    <p class="muted" style="margin: 0 0 8px">
                        <el-tag
                            v-if="quickVerifyFrom.tag"
                            size="small"
                            :type="quickVerifyFrom.type"
                        >
                            {{ quickVerifyFrom.tag }}
                        </el-tag>
                        <span v-else style="margin-left: 6px">
                            生成后的验证跑的是「阅读」App
                            的真源码（本机引擎）；差在环境——
                            登录态要预热、网络出口是本机。
                        </span>
                    </p>
                    <el-alert
                        v-if="quickVerifyError"
                        type="warning"
                        :closable="false"
                        show-icon
                        style="margin: 0 0 8px"
                        :title="'这次没验成：' + quickVerifyError"
                    />
                    <!-- 与规则页签同一套三态渲染：同一个 as_step_dict 产出的数据，
               这里若还用 ok 两态，「pass + 附注」会显示成绿色，两边矛盾 -->
                    <div
                        v-for="s in quickVerify.steps"
                        :key="s.name"
                        class="quick-step"
                    >
                        <el-tag size="small" :type="tagTypeOf(s)">{{
                            s.name
                        }}</el-tag>
                        <span class="muted">{{ s.detail }}</span>
                        <!-- strengthen-src：规则改了，这一步的结论就是旧规则的——过期要说，
                 下一步动作（单步调试）要给，别让人拿旧结论当现状保存 -->
                        <template v-if="staleVerifySteps.has(s.name)">
                            <el-tag size="small" type="warning"
                                >规则已改 · 结论过期</el-tag
                            >
                            <el-button
                                size="small"
                                link
                                type="primary"
                                @click="rerunStaleStep(s.name)"
                                >调试{{
                                    STEP_LABELS[s.name] || s.name
                                }}</el-button
                            >
                        </template>
                        <el-button
                            v-else-if="quickStepAction(s)"
                            size="small"
                            link
                            type="primary"
                            @click="openQuickStepAction(s)"
                        >
                            {{ quickStepAction(s).label }}
                        </el-button>
                    </div>
                    <p
                        v-if="quickVerify.steps && quickVerify.steps.length"
                        class="muted"
                        style="margin: 6px 0 0"
                    >
                        <b>{{ testSummary(quickVerify.steps).text }}</b>
                        <span v-if="quickVerify.steps.some((s) => s.has_notes)"
                            >（有疑点，看规则页签的步骤条）</span
                        >
                        <span>{{
                            summaryHint(testSummary(quickVerify.steps))
                        }}</span>
                        <el-button
                            v-if="quickNextAction"
                            size="small"
                            link
                            type="primary"
                            @click="openQuickStepAction(quickNextAction.step)"
                        >
                            {{ quickNextAction.action.label }}：{{
                                STEP_LABELS[quickNextAction.step.name] ||
                                quickNextAction.step.name
                            }}
                        </el-button>
                    </p>
                </div>
            </el-tab-pane>
            <el-tab-pane name="basic">
                <template #label>
                    <span class="tab-label" :title="tabDotHint('basic')"
                        >基本信息<i class="dot" :class="tabDot('basic')"></i
                    ></span>
                </template>
                <SourceFields
                    v-model:source="form"
                    :user-tags="userTags"
                    :is-new="isNew"
                    @update:user-tags="onUserTagsInput"
                >
                    <template #editor-fields>
                        <el-form-item label="启用"
                            ><el-switch v-model="form.enabled"
                        /></el-form-item>
                        <el-form-item label="备注"
                            ><el-input
                                v-model="form.bookSourceComment"
                                type="textarea"
                                :rows="2"
                        /></el-form-item>
                        <el-form-item label="健康状态"
                            ><el-switch
                                v-model="statusLocked"
                                :disabled="!currentStatus"
                                active-text="锁定"
                                inactive-text="自动"
                                inline-prompt
                            /><el-select
                                v-if="statusLocked"
                                v-model="manualStatus"
                                style="width: 170px; margin-left: 10px"
                                @change="commitDraft"
                                ><el-option
                                    v-for="t in statusTags"
                                    :key="t"
                                    :label="t"
                                    :value="t" /></el-select
                            ><span v-else class="muted"
                                >跟随校验结果{{
                                    currentStatus
                                        ? "：" + currentStatus
                                        : "（尚无校验结果）"
                                }}</span
                            ></el-form-item
                        >
                        <el-form-item label="编码"
                            ><el-input
                                v-model="form.charset"
                                placeholder="如 gbk，留空默认 utf-8"
                        /></el-form-item>
                        <el-form-item label="排序/权重"
                            ><el-input-number
                                v-model="form.customOrder"
                                :min="0"
                                controls-position="right" /><el-input-number
                                v-model="form.weight"
                                :min="0"
                                controls-position="right"
                                style="margin-left: 8px"
                        /></el-form-item>
                    </template>
                </SourceFields>
            </el-tab-pane>
            <el-tab-pane name="rules">
                <template #label>
                    <span class="tab-label" :title="tabDotHint('rules')"
                        >规则配置<i class="dot" :class="tabDot('rules')"></i
                    ></span>
                </template>
                <RuleWorkbench
                    ref="workbenchRef"
                    v-model:active-rule-tab="activeRuleTab"
                    :form="form"
                    :update-field="setPath"
                    :apply-assistant-result="applyAssistantResult"
                    :undo-assistant="undoAssistant"
                    @ran="expandTestFailures"
                />
            </el-tab-pane>
            <el-tab-pane name="ext">
                <template #label>
                    <span class="tab-label" :title="tabDotHint('ext')"
                        >扩展配置<i class="dot" :class="tabDot('ext')"></i
                    ></span>
                </template>
                <el-form
                    :label-width="isMobile ? 'auto' : '96px'"
                    :label-position="isMobile ? 'top' : 'right'"
                    size="small"
                >
                    <el-collapse v-model="extActive">
                        <el-collapse-item name="request" title="请求配置">
                            <el-form-item label="header">
                                <el-input
                                    v-model="form.header"
                                    type="textarea"
                                    :rows="3"
                                    placeholder='{"User-Agent":"...","Referer":"..."}'
                                />
                            </el-form-item>
                            <el-form-item label="loginUrl">
                                <el-input
                                    v-model="form.loginUrl"
                                    placeholder="登录页 URL（可选）"
                                />
                            </el-form-item>
                            <el-form-item label="loginCheckJs">
                                <el-input
                                    v-model="form.loginCheckJs"
                                    type="textarea"
                                    :rows="2"
                                    placeholder="登录检测 JS（可选）"
                                />
                            </el-form-item>
                            <el-form-item label="并发限制">
                                <el-input-number
                                    v-model="form.concurrentRate"
                                    :min="1"
                                    controls-position="right"
                                />
                            </el-form-item>
                        </el-collapse-item>
                        <el-collapse-item name="discover" title="发现配置">
                            <!-- **不是一个中立的开关**：`enabledExplore` 由配置推导，
                   这里只表达「配了但不想显示」这一个例外。原来的开关会让用户
                   手动维护一个算得出来的状态——实测 739 条开着却没配置、
                   133 条有配置却关着，两边都是错的 -->
                            <el-form-item label="发现">
                                <span v-if="!hasExploreConfig" class="muted">
                                    未配置发现规则，不会出现在 App 的发现页
                                </span>
                                <template v-else>
                                    <el-checkbox v-model="hideExplore"
                                        >在 App 的发现页隐藏</el-checkbox
                                    >
                                    <span
                                        class="muted"
                                        style="margin-left: 8px"
                                    >
                                        留空则跟随配置（配了就显示）
                                    </span>
                                </template>
                            </el-form-item>
                            <el-form-item label="exploreUrl">
                                <el-input
                                    v-model="form.exploreUrl"
                                    type="textarea"
                                    :rows="3"
                                    placeholder='[{"title":"分类","url":"/list?page={{page}}"}]'
                                />
                            </el-form-item>
                            <p class="muted" style="margin: 0 0 8px">
                                <b
                                    v-if="!form.exploreUrl"
                                    style="color: #e6a23c"
                                >
                                    还没填 exploreUrl。开启发现也不会有发现页。
                                </b>
                                ruleExplore 结构较复杂，可在「原始
                                JSON」里编辑。
                            </p>
                        </el-collapse-item>
                        <el-collapse-item name="interaction" title="交互与事件">
                            <el-form-item label="customButton">
                                <el-switch v-model="form.customButton" />
                            </el-form-item>
                            <el-form-item label="eventListener">
                                <el-switch v-model="form.eventListener" />
                            </el-form-item>
                            <el-form-item label="variableComment">
                                <el-input
                                    v-model="form.variableComment"
                                    type="textarea"
                                    :rows="2"
                                    placeholder="变量说明（可选）"
                                />
                            </el-form-item>
                            <el-form-item label="jsLib">
                                <el-input
                                    v-model="form.jsLib"
                                    type="textarea"
                                    :rows="3"
                                    placeholder="公共 JS 库（可选）"
                                />
                            </el-form-item>
                        </el-collapse-item>
                    </el-collapse>
                </el-form>
            </el-tab-pane>

            <el-tab-pane name="raw">
                <template #label>
                    <span class="tab-label" :title="tabDotHint('raw')"
                        >原始 JSON<i class="dot" :class="tabDot('raw')"></i
                    ></span>
                </template>
                <p class="muted" style="margin: 0 0 8px">
                    原始兜底：可直接编辑整条书源
                    JSON。建议先点「从表单生成」再修改。
                </p>
                <el-alert
                    v-if="rawDirty"
                    type="warning"
                    :closable="false"
                    show-icon
                    style="margin-bottom: 8px"
                    title="你正在手改这段 JSON。点「从表单生成」会覆盖你的改动。"
                />
                <el-input
                    v-model="rawJsonText"
                    type="textarea"
                    :rows="18"
                    class="raw-json"
                    @input="rawDirty = true"
                />
                <p v-if="rawJsonError" style="color: #f56c6c; margin: 6px 0 0">
                    {{ rawJsonError }}
                </p>
                <div class="toolbar" style="margin-top: 8px">
                    <el-button size="small" @click="syncRawFromForm"
                        >从表单生成</el-button
                    >
                    <el-button size="small" type="primary" @click="applyRawJson"
                        >应用到表单</el-button
                    >
                </div>
            </el-tab-pane>
        </el-tabs>
    </div>
</template>

<style scoped>
.source-editor {
    height: 100%;
    display: flex;
    flex-direction: column;
    min-height: 0;
}

/* 在途运行条：**全局**（每个页签都看得见），照原型那条：主色浅底的窄条 + 右侧动作。
   只有「在等什么 / 看明细 / 取消」三件事，进度与逐字段过程都归明细弹窗 */
.run-strip {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 5px 14px;
    background: var(--el-color-primary-light-9, #ecf5ff);
    border-bottom: 1px solid var(--el-color-primary-light-8, #d9ecff);
    color: var(--el-color-primary);
    font-size: 12px;
}
.run-strip .grow {
    flex: 1 1 auto;
}

.source-tabs {
    flex: 1 1 auto;
    min-height: 0;
    padding: 0 12px 12px;
}
/* el-tabs 的内部结构不是本组件渲染的，scoped 直写不生效，走 :deep()
   （el-tabs 在本组件子树内，data-v 在根上，:deep 能命中） */
.source-tabs :deep(.el-tabs__header) {
    flex: 0 0 auto;
}
.source-tabs :deep(.el-tabs__content) {
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    overflow-x: hidden;
}
.tab-label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
}
.quick-verify {
    border-top: 1px solid #ebeef5;
    margin-top: 4px;
    padding-top: 8px;
}
.quick-step {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 3px 0;
}
.raw-json :deep(textarea) {
    font-family: Consolas, Monaco, monospace;
    font-size: 12px;
}
</style>
