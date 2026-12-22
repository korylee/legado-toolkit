import { STEP_LABELS } from "./steps.js";
// 执行时间线的事件文案（jvm-batch-timeline）——**唯一的一份**。
//
// 后端给的是骨架事件（ts + kind + 字段），这里负责说成人话：主行只展示必要的执行方式
// 与失败原因，不编造后端没给的数字（比如预计剩余时间）。tone: info | warn | error，前端据此上色。
//
// 同一个事件名在不同任务 kind 下不是同一句话（`done` 在校验数的是条数、在调试是一次起跑），
// 所以取词按 `opts.jobKind` 分派；不传 = 老调用 = 批量校验那套词。
//
// `ai_*` 不在这里取词：那一轮的字段名与四态是 AI 补全弹窗的读者，取词在
// `utils/agentRun`（唯一一份），这里只分派。
import { agentEventLine } from "./agentRun.js";
import { ASSISTANT_PHASE_TEXT } from "./assistant.js";

// 「这一块走的是哪条引擎」的取词（**唯一一份**）：块开始/结束/失败三处都说它。
// 各写一遍时，分歧正好落在不报错的地方——同一块开头说 Gradle、结尾说常驻引擎。
// 值域由后端给（`backend/jobs/jvm_exec.py` 的 execution_mode：daemon / gradle）。
const DEBUG_CODE_TEXT = {
  2: "零事件",
  3: "超时（已收到部分结果）",
  4: "入参/输入错误",
  5: "事件流截断",
};

// 「引擎阶段」的取词（jvm_exec 的 engine.stage 事件）：事件码在 ev.stage，不在 data 里。
const ENGINE_STAGE_TEXT = {
  daemon_request: "常驻引擎校验",
  queue_wait: "等待空闲引擎",
};


const secText = (v) => (v != null ? `${v} 秒` : "");

const JOB_EVENT_TEXT = {
  jvm_debug: {
    running: () => ({ text: "开始调试", tone: "info" }),
    done: (d) => {
      const codeText = DEBUG_CODE_TEXT[d.code];
      return codeText
        ? { text: `调试结束：${codeText}${d.cost_sec != null ? " · " + d.cost_sec + " 秒" : ""}`, tone: "warn" }
        : { text: `调试完成${secText(d.cost_sec)}`, tone: "info" };
    },
    failed: (d) => ({ text: `调试中止${d.reason ? "：" + String(d.reason).replace(/^本机调试：/, "") : ""}`, tone: "error" }),
  },
  stage_assistant: {
    running: () => ({ text: "AI 补全进行中", tone: "info" }),
    done: (d) => ({ text: d.ok === false ? `AI 补全未通过${d.reason ? "：" + d.reason : ""}` : "AI 补全完成", tone: d.ok === false ? "warn" : "info" }),
    failed: (d) => ({ text: `AI 补全未通过${d.reason ? "：" + d.reason : ""}`, tone: "error" }),
  },
  generate_source: {
    running: (d) => ({ text: `开始生成：${d.keyword ? "关键词「" + d.keyword + "」" : d.url || ""}`, tone: "info" }),
    done: (d) => d.passed === false
      ? { text: `生成中止${d.stop ? "：" + d.stop : ""}`, tone: "error" }
      : { text: "生成完成：四段全部通过", tone: "info" },
    failed: (d) => ({ text: `生成失败${d.reason ? "：" + d.reason : ""}`, tone: "error" }),
  },

  jvm_run: {
    running: (d) => ({ text: `开始校验${d.sources != null ? "：" + d.sources + " 条源" : ""}${d.chunks != null ? "，分 " + d.chunks + " 块" : ""}`, tone: "info" }),
    done: (d) => ({ text: `校验完成${d.count != null ? "：共 " + d.count + " 条" : ""}${d.cost_sec != null ? " · " + d.cost_sec + " 秒" : ""}`, tone: "info" }),
    failed: (d) => ({ text: `校验失败${d.reason ? "：" + d.reason : ""}`, tone: "error" }),
  },
};
JOB_EVENT_TEXT.check = JOB_EVENT_TEXT.jvm_run;

function jobEventText(jobKind, to, data) {
  const kind = jobKind || (data.chunks != null || data.sources != null || data.count != null
    ? "jvm_run" : "generate_source");
  const line = (JOB_EVENT_TEXT[kind] || {})[to];
  if (line) return line(data);
  if (to === "cancelled") return { text: "已取消", tone: "warn" };
  if (to === "resumed") return { text: `第 ${(data.index ?? 0) + 1} 块 上次已完成，本次不重跑`, tone: "info" };
  return null;
}

function formatStateEvent(ev, opts = {}) {
  const data = (ev.data && typeof ev.data === "object") ? ev.data : {};
  const entity = String(ev.entity || "");
  const to = String(ev.to || "");
  const stage = STEP_LABELS[ev.stage] || ev.stage || "";
  const head = stage ? stage + " · " : "";
  const sec = (v) => (v != null ? `${v} 秒` : "");
  if (entity === "ai_call" || entity === "candidate") return agentEventLine(ev);
  if (entity === "job") {
    const line = jobEventText(String(opts.jobKind || ""), to, data);
    if (line) return line;
  }
  if (entity === "assistant") {
    const phase = ASSISTANT_PHASE_TEXT[String(data.code || "")] || String(data.code || "");
    if (to === "running") return { text: `${head}AI 补全${phase ? "：" + phase : ""}`, tone: "info" };
    if (to === "done") return { text: `${head}AI 补全完成`, tone: "info" };
    if (to === "failed") return { text: `${head}AI 补全未通过${data.reason ? "：" + data.reason : ""}`, tone: "error" };
  }
  if (entity === "stage") {
    if (to === "running") {
      if (data.action === "retry" || data.round != null) return { text: `${head}第 ${data.round || 1} 轮重试${data.reason ? "：" + data.reason : ""}`, tone: "warn" };
      if (data.action === "webview_url" || data.url) return { text: `${head}URL 已挂 webView`, tone: "info" };
      if (data.action === "rules_applied" || data.fields) return { text: `${head}规则已写入`, tone: "info" };
      return { text: `${head}开始`, tone: "info" };
    }
    if (to === "done") return { text: `${head}通过`, tone: "info" };
    if (to === "failed") return { text: `${head}没过${data.reason ? "：" + data.reason : ""}`, tone: "error" };
    if (to === "skipped") return { text: `${head}跳过${data.reason ? "：" + data.reason : ""}`, tone: "warn" };
    if (to === "debugging") return { text: `${head}调试页面`, tone: "info" };
    if (to === "debugged") return { text: `${head}调试完成${sec(data.cost_sec)}`, tone: "info" };
    if (to === "debug_retry") return { text: `${head}直连失败，切代理重试`, tone: "warn" };
    if (to === "confirmed") return { text: `${head}已由正文确认`, tone: "info" };
    if (to === "fallback_failed") return { text: `${head}候选回退失败`, tone: "warn" };
  }
  if (entity === "material") {
    if (to === "blocked") return { text: `${head}材料被拦截，先过验证`, tone: "warn" };
    if (to === "rendered") return { text: `${head}已自动渲染`, tone: "info" };
    if (to === "unsettled") return { text: `${head}渲染后数据还在填，可能是半成品`, tone: "warn" };
    if (to === "skipped") return { text: `${head}渲染升级跳过${data.reason ? "：" + data.reason : ""}`, tone: "info" };
    if (to === "webview_applied") return { text: `已给 ${data.path || "URL 规则"} 加 webView（复核通过）`, tone: "info" };
    if (to === "header_applied") {
      const head2 = data.scope === "image" ? "已把图片请求头写进正文规则" : "已把请求头写进扩展配置";
      return { text: data.status === "applied" ? head2 : `请求头没落成：${data.reason || "复核没过"}`, tone: data.status === "applied" ? "info" : "warn" };
    }
    if (to === "webview_rejected") return { text: `webView 复核没过，已退回：${data.reason || "原因未记录"}`, tone: "warn" };
    if (to === "webview_skipped") return { text: `没有自动改源：${data.reason || "没有可挂位置"}`, tone: "info" };
  }
  if (entity === "candidate") {
    const who = data.field || ev.field || "";
    if (to === "derived") return { text: `${head}已按 webJs 输出派生规则`, tone: "info" };
    if (to === "skipped") return { text: `${head}候选跳过${data.reason ? "：" + data.reason : ""}`, tone: "warn" };
    if (to === "weak") return { text: `${head}证据不足（${who || "候选"}）`, tone: "warn" };
  }
  if (entity === "verify") {
    if (to === "passed") return { text: `${head}通过`, tone: "info" };
    if (to === "failed") return { text: `${head}验收没过${data.reason ? "：" + data.reason : ""}`, tone: "error" };
  }
  if (entity === "engine") {
    if (to === "preparing") return { text: "准备引擎", tone: "info" };
    if (to === "prepared") return { text: "引擎就绪", tone: "info" };
    if (to === "waiting") return { text: `等待引擎${sec(data.elapsed_sec)}`, tone: "info" };
    if (to === "stage") {
      const detail = [
        ENGINE_STAGE_TEXT[ev.stage] || ev.stage || "",
        data.cost_sec != null ? sec(data.cost_sec) : "",
      ].filter(Boolean).join(" · ");
      return { text: `引擎：${detail}`, tone: "info" };
    }
  }
  if (entity === "chunk") {
    if (to === "running") return { text: `第 ${(data.index ?? 0) + 1} 块开始`, tone: "info" };
    if (to === "done") return { text: `第 ${(data.index ?? 0) + 1} 块完成${data.count != null ? "（" + data.count + " 条）" : ""}`, tone: "info" };
    if (to === "failed") return { text: `第 ${(data.index ?? 0) + 1} 块失败${data.reason ? "：" + data.reason : ""}`, tone: "error" };
    if (to === "stalled") return { text: `第 ${(data.index ?? 0) + 1} 块停滞`, tone: "warn" };
  }
  if (entity === "debug") {
    if (to === "line") return { text: String(data.text || ""), tone: data.tone === "error" ? "error" : "info" };
    if (to === "running") return { text: "开始调试", tone: "info" };
    if (to === "done") return { text: `调试完成${sec(data.cost_sec)}`, tone: "info" };
    if (to === "failed") return { text: `调试中止：${data.reason || "原因未记录"}`, tone: "error" };
  }
  if (entity === "repair") {
    if (to === "diagnosed") return { text: `${head}定位请求条件`, tone: "info" };
    if (to === "candidate") {
      const scope = data.scope === "source" ? "源级请求条件" : "URL 请求条件";
      const ok = data.ok === true || data.status === "applied" || data.status === "already";
      return {
        text: `${head}复核${scope}：${ok ? "通过" : "未通过"}${!ok && data.reason ? "（" + data.reason + "）" : ""}`,
        tone: ok ? "info" : "warn",
      };
    }
    if (to === "done") {
      return data.applied
        ? { text: `${head}自动修复通过引擎复核`, tone: "info" }
        : { text: `${head}没有可落地的修复${data.reason ? "：" + data.reason : ""}`, tone: "warn" };
    }
    if (to === "needs_evidence") {
      return { text: `${head}自动修复需要补充证据${data.reason ? "：" + data.reason : ""}`, tone: "warn" };
    }
    if (to === "failed") {
      return { text: `${head}自动修复失败${data.reason ? "：" + data.reason : ""}`, tone: "error" };
    }
  }
  if (entity === "login_check") {
    if (to === "running") return { text: `${head}生成过验证规则`, tone: "info" };
    if (to === "done") return { text: `${head}过验证规则已写入`, tone: "info" };
    if (to === "failed") return { text: `${head}过验证规则生成失败`, tone: "warn" };
  }
  return { text: `${entity}.${to}`, tone: "info" };
}

export function formatTimelineEvent(ev, opts = {}) {
  if (!ev) return { text: "", tone: "info" };
  if (ev.entity) return formatStateEvent(ev, opts);
  return { text: String(ev.kind || ""), tone: "info" };
}

export function groupTimelineLines(lines) {
  const out = [];
  const opened = new Set();
  for (const line of Array.isArray(lines) ? lines : []) {
    if (!line) continue;
    const idx = line.index != null ? Number(line.index) : null;
    if (idx == null) {
      out.push({ key: line.seq, line, depth: 0, chunk: false });
      continue;
    }
    const first = !opened.has(idx);
    opened.add(idx);
    out.push({ key: line.seq, line, depth: first ? 0 : 1, chunk: true });
  }
  return out;
}

// 失败源一行：名字优先，理由收尾——「哪条源、为什么」一眼可读
export function formatFailureLine(item) {
  if (!item) return { title: "", detail: "" };
  const who = item.name || item.url || "（无名）";
  const state = item.state && item.state !== "ok" ? `（${item.state}）` : "";
  return { title: who, detail: `${state}${item.reason || ""}`.trim() };
}
