// 右栏「结果」档的渲染模型：**判定与规模贴表头、样本摆中间、量挂表尾**——
// 量、样本、判定三件事在同一张表里对齐，不用四处找。
//
// 判据不在这里：这一步取到了什么由 `debugStepResult` 算（引擎的结构化结果，没有才回落
// 事件原文），这里只回答「摆成什么形状」。三种主体按**步骤**挑——读过一次就够的屏幕约定，
// 写死在这张表里，不去通用推断：
//   条目表    搜索 / 发现 / 目录（列表步要人工抽查「我取到的这几条对不对」）
//   键值表    详情（单值步没有「条数」，样本就是值本身）
//   两段文字  正文（要看有没有被截断、混进导航或广告）
// 兜底：拿不到 structured（老结果 / 非本机结果）时，把事件行里记到的字段值摆成键值表。
//
// 纯函数：不 import vue、不调 API，node 测试直接驱动。

import {
  STEP_FIELDS,
  resultColumns,
  stepFieldTable,
  stepResult,
  structuredList,
} from "./debugStepResult.js";
import { verdictLabel, verdictTagType } from "./stepStrip.js";

//: 条目表列几条：列表步要人工核对样本，三条够看出「选择器多选/漏选了一类节点」
const SAMPLE = 3;

/** 表体：前 N 条 + 末条；中间还有条目时插一行间隙标记（不许让「末条」读成下一条） */
function sampleRows(rows, sample = SAMPLE) {
  if (rows.length <= sample) return rows.slice();
  const head = rows.slice(0, sample);
  const tail = rows[rows.length - 1];
  const gap = rows.length - sample - 1;
  return gap > 0 ? [...head, { __gap: gap }, tail] : [...head, tail];
}

/** 表尾的样本说明：**样本与总量分开说**（前 3 条 + 末条 / 共 N 条） */
function listFoot({ rows, total, truncated }) {
  const denom = Number.isFinite(total) ? `共 ${total} 条`
    : (truncated ? `样本 ${rows} 条` : `共 ${rows} 条`);
  return rows > SAMPLE ? `前 ${SAMPLE} 条 + 末条 / ${denom}` : denom;
}

/** 事件行只记中文名，键值表要按原型摆字段名（name / author / intro）——按 label 反查回去 */
function keyOfLabel(name, label) {
  const def = (STEP_FIELDS[name] || []).find((item) => item.label === label);
  return def ? def.key : label;
}

/** 调试结果里的 HTTP 重定向事实（后端 `core.debug_steps` 解析，前端只做形状归一）。 */
function redirectOf(step) {
  const raw = step && step.redirect;
  if (!raw || typeof raw !== "object") return null;
  const to = String(raw.to || "").trim();
  if (!to) return null;
  const code = Number(raw.code);
  return { code: Number.isFinite(code) && code > 0 ? code : null, to };
}

/**
 * @param {Object} step 结果体里的这一步（`name` / `verdict` / `reason` / `values` / `structured`）
 * @returns {{verdictTag: Object|null, reason: string, scale: Object|null, subject: Object,
 *            columnTotals: Array|null, totals: Array, foot: string}}
 *  - `scale` = 表头上那个量（`strong` 带单位，`rest` 是限定它的名词）
 *  - `subject.kind` = `table` / `pairs` / `text`；条目表另有 `allRows`（引擎全部条目，
 *    给「看全部」用），`rows` 里可能插一行 `{__gap: n}`
 *  - `columnTotals` 与条目表的列**逐列对齐**（表尾量就是它，数的是引擎给的全部条目）
 *  - `totals` = 非条目表那一行表尾事实；`foot` = 条目表的样本说明
 */
export function stepResultView(step = {}) {
  const summary = stepResult(step);
  const list = structuredList(step);
  const table = list && list.rows.length ? list : null;
  const content = summary.content;
  const name = summary.name;

  let subject;
  let scale = null;
  let columnTotals = null;
  const totals = [];
  let foot = "";

  // 列表步的规模来自「引擎解析出的总数」（没有才回落事件里的 ◇ 行）——**有表没表都先给表头**：
  // 拿不到 structured 时，目录也该在表头看见「108 章」
  if (["search", "explore", "toc"].includes(name) && Number.isFinite(summary.total)) {
    scale = name === "toc"
      ? { strong: `${summary.total} 章`, rest: "" }
      : { strong: `${summary.total} 条`, rest: "书目" };
  }

  if (table) {
    // 列只摆这一步「该摆且真有」的那些：原型里搜索是书名 / 作者 / 详情链接三列；
    // 引擎这次没给链接（目录只回了章节名）时链接列不摆——空列会读成「一个都没取到」
    const have = new Set(Object.keys(table.rows[0] || {}));
    const columns = resultColumns(name).filter((col) => have.has(col.key));
    subject = {
      kind: "table",
      columns,
      rows: sampleRows(table.rows),
      allRows: table.rows,
    };
    // 表尾量数的是**引擎给的全部条目**，不是列出来的那几条：三条样本碰巧都有值，
    // 不代表这一列取到了——这一行答的是「哪一列是空的」
    columnTotals = columns.map((col) => {
      const filled = table.rows.filter((row) => row[col.key]).length;
      return { text: String(filled), bad: filled === 0 };
    });
    foot = listFoot({ rows: table.rows.length, total: table.total, truncated: table.truncated });
  } else if (name === "content") {
    subject = { kind: "text", first: content.firstLine, last: content.lastLine };
    if (content.hasText) {
      scale = {
        strong: content.pages == null ? "" : `${content.pages} 页`,
        rest: content.chars ? `${content.chars} 字符` : "",
      };
      totals.push(`下一页 ${content.nextLinks.length} 条`);
      // 引擎样本被自己的上限截短时要自报，否则「N 字符」会被读成全文
      if (content.sampleChars && content.sampleChars < content.chars) {
        totals.push(`引擎样本只到 ${content.sampleChars} 字符`);
      }
    }
  } else {
    // 有 structured = 引擎那套固定字段（含它给成空的）；没有就只有事件行里记到的值，
    // 那种情形**不给分母**（字段集读不到，不是字段都是空的）
    const fields = stepFieldTable(step);
    const items = fields || summary.fields.map((field) => ({
      key: keyOfLabel(name, field.label),
      value: field.value,
    }));
    subject = { kind: "pairs", items };
    if (items.length) {
      const filled = items.filter((item) => item.value).length;
      totals.push(fields ? `取到 ${filled} / ${items.length} 个字段` : `取到 ${filled} 个字段`);
      if (fields) scale = { strong: `${filled}/${items.length}`, rest: "字段" };
    }
  }

  const verdict = String(step.verdict || "").trim();
  return {
    redirect: redirectOf(step),
    // 没跑过的步骤不给判定芯片：「无法判定」会被读成「跑过但判不出来」（同 `stepStrip.dotClass`）
    verdictTag: verdict
      ? { label: verdictLabel(verdict),
          type: verdictTagType(verdict, !!step.has_notes) }
      : null,
    reason: summary.reason,
    scale: scale && (scale.strong || scale.rest) ? scale : null,
    subject,
    columnTotals,
    totals,
    foot,
  };
}