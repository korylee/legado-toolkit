// 任务（jobs）状态与阶段的中文词——唯一词表在 ./statusCatalog.js。
//
// 失败原因（原来这里有个 `jobFailReason(resultJson)` 从 result_json 里抠 `error`）
// 已由后端下发：轻量行与观测帧都带 `error`（口径见 `backend/api/jobs._error_text`），
// 前端不再解析那份上百 KB 的结果体。
import { displayJobPhase } from "./statusCatalog.js";
import { STEP_LABELS } from "./steps.js";
import { pad2 } from "./time.js";


//: 任务的执行方式（结果里的 `execution_mode`，取值定义在 backend/jobs/jvm_exec.py）。
//: 「Gradle 回退」是最要紧的一档——它意味着这次没走常驻引擎、比预期慢，
//: 而这正是用户在进度迟迟不动时想知道的。
const EXECUTION_MODE_LABELS = {
  daemon: "常驻引擎",
  gradle_fallback: "Gradle 回退",
  unknown: "未确定",
};

export function executionModeLabel(mode) {
  return EXECUTION_MODE_LABELS[mode] || mode || "";
}

//: 任务状态与类型（**唯一一份**）：任务中心列表、明细弹窗、列表页在跑条都读这里。
//: 后端只出状态字面量与 kind 枚举，中文句子在这一层按码取词。

const KIND_LABELS = {
  check: "校验",
  jvm_run: "本机引擎校验",
  jvm_debug: "本机引擎调试",
  stage_assistant: "AI 补全",
  repair: "自动修复",
  generate_source: "AI 生成",
  add: "添加书源",
  ping: "连通性检查",
};

// ---------------------------------------------------------------- 任务分类
//
// 任务中心按**类目**分页签（全部 / 校验 / 调试 / AI）。映射只在这份——后端
// kinds 是平铺的名字，谁需要分类谁在这里查；后端再抄一份，加一个 kind 就要
// 两边同时改，漏一边的任务会**从所有页签里消失**（页签是排除式过滤）。

export const JOB_CATEGORIES = [
  { key: "check", label: "校验", kinds: ["jvm_run", "check"] },
  { key: "debug", label: "调试", kinds: ["jvm_debug"] },
  // 自动修复是 AI 提议 + 引擎验收，与补全同属一类
  { key: "ai", label: "AI / 修复", kinds: ["stage_assistant", "generate_source", "repair"] },
  { key: "ops", label: "维护", kinds: ["add", "ping"] },
];

/** 某个 kind 属于哪个类目；没登记的返回 null（界面据此落「其他」，不藏起来）。 */
export function jobCategoryOf(kind) {
  const k = String(kind || "");
  for (const c of JOB_CATEGORIES) {
    if (c.kinds.includes(k)) return c.key;
  }
  return null;
}



export function jobStatusType(status) {
  return status === "done" ? "success" : status === "failed" ? "danger" : "warning";
}

/** 进度条的 `status`：Element Plus 只有 success / exception / warning 三档，
 *  而任务状态有五档——少映射一档是**静默画错**，不报错也不失败：
 *  `cancelled` 落进 `success` 就是一根绿色满条，与头部「已取消」标签自相矛盾。
 *  `unknown` 取中性：它只是「SSE 没拿到终态」，库里那条可能早就跑完了，
 *  画成功和画失败都是编。 */
export function jobProgressStatus(status) {
  if (status === "failed") return "exception";
  if (status === "cancelled") return "warning";
  if (status === "done") return "success";
  return undefined;   // 排队 / 在跑 / unknown：中性
}

/** 「这批校验后变坏了」：目标档在**后端下发的**需要动手档里（需登录 / 需翻墙 /
 *  已失效）。档位名单走 `GET /api/sources/tags/meta`（真源 core/models 的
 *  HEALTH_NEEDS_ACTION），前端不另存一份——多一个档就是少报一批，且不报错。
 *  名单还没到位时返回 false：宁可不标红，也不乱标。 */
export function isWorseHealth(to, needsAction) {
  return (Array.isArray(needsAction) ? needsAction : []).includes(to);
}

/** 后端时间戳是**本地时间字符串**（无时区）。自己按字段解析，不用 Date 解析字符串：
 *  各浏览器对 `YYYY-MM-DD HH:mm:ss` 的解释不一致。解析不了返回 0——
 *  调用方据此不出文案，宁可不说，也不要猜出一个「刚刚」。 */
const STAMP_RE = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})/;

function stampMs(stamp) {
  const m = STAMP_RE.exec(String(stamp || ""));
  if (!m) return 0;
  const at = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime();
  return Number.isNaN(at) ? 0 : at;
}

function durationText(sec) {
  if (sec < 60) return sec + " 秒";
  const min = Math.floor(sec / 60);
  if (min < 60) return min + " 分 " + (sec % 60) + " 秒";
  return Math.floor(min / 60) + " 小时 " + (min % 60) + " 分";
}

/** 「已经跑了多久」。批量校验是分钟级，这是用户最想知道的数，且是**已发生的耗时**，
 *  不是 ETA（编 ETA 在组件注释里是明令禁止的）。时钟对不上（负数）时取 0。 */
export function jobSpentText(createdAt, now = Date.now(), finishedAt = "") {
  const start = stampMs(createdAt);
  if (!start) return "";
  const end = stampMs(finishedAt) || now;
  return durationText(Math.max(0, Math.floor((end - start) / 1000)));
}

/** 「多久以前更新过」：进度停住时这个数会一直涨，它就是「还在推进吗」的判据。 */
export function jobAgoText(stamp, now = Date.now()) {
  const at = stampMs(stamp);
  if (!at) return "";
  const sec = Math.max(0, Math.floor((now - at) / 1000));
  return sec < 5 ? "刚刚" : durationText(sec) + "前";
}

/** 终态：不会再变的状态（删除、重试只对这些开放）。
 *
 *  `unknown` 也算终态：它是 SSE 重连到上限仍没拿到终态时的兜底，而库里那条很可能
 *  早就跑完了。不把它算进来的话，这条任务在界面上**永远清不掉、也重试不了**。 */
export function jobIsTerminal(status) {
  return ["done", "failed", "cancelled", "unknown"].includes(status);
}

/** 在跑：还占着执行槽的状态。「进行中」的档位口径在后端（`_STATUS_SCOPES`），
 *  这里只回答单个任务的字面量问题——两处判的东西不同，不是同一件事。 */
export function jobIsInFlight(status) {
  return ["pending", "running", "cancel_requested"].includes(status);
}

export function jobCanCancel(kind) {
  return kind !== "ping";
}

/** 取消的后果说明（**唯一一份**：任务中心的行内取消与明细弹窗共用）。
 *
 *  jvm_run 是**块级中止**：当前块在跑 Gradle（`subprocess.run`，同步子进程，取消信号
 *  进不去），后端等它收尾后才停后续块（`jvm_exec` 里 `cancelled` 的检查点在块之间）。
 *  不写清这点，用户点完取消看到进度还在动，只会以为按钮坏了。 */
export function jobCancelHint(kind) {
  return kind === "jvm_run"
    ? "正在跑的这一块会跑完（Gradle 子进程不能中途打断），之后的块不再启动；已产出的结果保留。"
    : "取消后任务不会继续推进，已产生的结果会保留。";
}

/** 列表「摘要」列的唯一判据（任务中心桌面表格与移动卡片共用）。
 *
 *  错误优先；有校验结论就给通过/未通过/变化；在跑的任务给阶段与计数
 *  （生成按段报）。`pct` 只在有 total 时给——没有总数的任务不画一根假的 0% 进度条。
 *  `tone`：error / bad（有未通过）；其余用默认字色。
 */
export function jobRowSummary(row) {
  const r = row || {};
  if (r.error) return { text: String(r.error), tone: "error", pct: null };
  if (r.summary) {
    const s = r.summary;
    const text = `通过 ${s.ok} · 未通过 ${s.fail}`
      + (s.changed_total ? ` · 变化 ${s.changed_total} 条` : "");
    return { text, tone: Number(s.fail) > 0 ? "bad" : "ok", pct: null };
  }
  if (!jobIsInFlight(r.status)) return { text: "", tone: "muted", pct: null };
  const total = Number(r.total || 0);
  const progress = Number(r.progress || 0);
  const pct = total > 0
    ? Math.min(100, Math.round((progress / total) * 100)) : null;
  // 生成任务的 phase 就是段名（search / toc…），走 STEP_LABELS 取中文
  const phase = STEP_LABELS[String(r.phase || "")] || displayJobPhase(r);
  if (r.kind === "generate_source" && total > 0) {
    return {
      text: `第 ${progress + 1} / ${total} 段` + (phase ? ` · ${phase}` : ""),
      tone: "muted", pct,
    };
  }
  const stageRaw = String(r.subject_stage || "");
  const stage = STEP_LABELS[stageRaw] || stageRaw;
  const parts = [
    stage ? `段：${stage}` : "", phase,
    total > 0 ? `${progress} / ${total}` : "",
  ].filter(Boolean);
  return { text: parts.join(" · ") || "等待开始", tone: "muted", pct };
}

/** 列表任务列的副行：在跑显示已用时长（`jobSpentText`），结束显示提交时刻。 */
export function jobWhenText(row, now = Date.now()) {
  const r = row || {};
  if (jobIsInFlight(r.status)) {
    const spent = jobSpentText(r.created_at, now);
    if (spent) return `已跑 ${spent}`;
  }
  return jobShortStamp(r.created_at, now);
}

/** 提交时刻的短写法：同一年省略年份。 */
function jobShortStamp(stamp, now = Date.now()) {
  const at = stampMs(stamp);
  if (!at) return "";
  const d = new Date(at);
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  if (d.getFullYear() === new Date(now).getFullYear())
    return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`;
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}


export function jobKindLabel(kind) {
  return KIND_LABELS[kind] || kind || "任务";
}

//: 明细弹窗标题的取词（**唯一一份**）。不用 `jobKindLabel`：任务中心那颗要精确
//: （「本机引擎校验」分清于「校验」），而标题里精确名会把「××进行中」拖成一句话，
//: 且旧词「一键」还挂在 `generate_source` 那行上——两处要的短词不同，不是同一件事。
const TITLE_WORDS = {
  check: "校验",
  jvm_run: "校验",
  jvm_debug: "调试",
  stage_assistant: "AI 补全",
  repair: "自动修复",
  generate_source: "AI 生成",
};

export function jobDetailTitle(kind, inFlight) {
  const word = TITLE_WORDS[String(kind || "")] || jobKindLabel(kind);
  return word + (inFlight ? "进行中" : "明细");
}
