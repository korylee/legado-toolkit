// 本步实测摘要：从**事件原文**里取有据可查的统计与字段值，给规则框下方的
// 「本步实测」区展示。事件行不是字段值列表——条数只认 `◇X总数` / `└列表大小`，
// 字段值只认 `┌获取X` 的紧邻 `└` 行（多行值拼接；单独一行 `└` 是引擎明确记下的空值）。
// 上游记账边界（改判据先看那边的 Debug.log）：搜索/发现段只有**首条书**记全字段
// （BookList.getSearchItem 的 log=index==0），详情段每字段都记（BookInfo），
// 目录段只有 `◇章节名称/章节链接` 一行样本（BookChapterList），
// 正文段有章节名与正文全文（BookContent）。取不到就不显示，不造「未取到」。

function text(value) {
  return String(value == null ? "" : value).trim();
}

/**
 * `┌获取X` 之后第一个 `└` 开头的行即值。多行值（`└\n正文全文`）继续吞到下一行
 * 直到下一个事件记号（┌/◇/≡/⇒/︾/︽）或结尾。单独一行 `└` = 空值，返回 ""。
 */
function observedField(values, event) {
  for (let i = 0; i < values.length; i += 1) {
    if (text(values[i]) !== `┌获取${event}`) continue;
    const first = text(values[i + 1] || "");
    if (!first.startsWith("└")) return "";
    let value = first.slice(1);
    let j = i + 2;
    for (; j < values.length; j += 1) {
      const line = text(values[j]);
      if (/^[┌◇≡⇒︾︽]/.test(line)) break;
      value += "\n" + line;
    }
    return value.trim();
  }
  return null; // null = 事件里根本没记这个字段
}

function observedCount(step, values) {
  const expected = step === "toc" ? /^(?:◇目录总数|└列表大小)[:：](\d+)$/
    : /^(?:◇书籍总数|└列表大小)[:：](\d+)$/;
  for (const line of values) {
    const matched = text(line).match(expected);
    if (matched) return Number(matched[1]);
  }
  return null;
}

/**
 * `◇X:值` 形态的事件行。目录段**没有** `┌获取X` 那对行——它记的是
 * `◇章节名称:第1页` / `◇章节链接:…`（上游 `BookChapterList` 只打一行样本），
 * 用 `observedField` 去读恒为空；`┌获取章节名称` 只在**正文**段（`BookContent.kt`）。
 */
function observedSample(values, event) {
  const pattern = new RegExp(`^◇${event}[:：](.+)$`);
  for (const line of values) {
    const matched = text(line).match(pattern);
    if (matched) return matched[1].trim();
  }
  return null;
}

/** 一条字段定义 → 事件里的值：`sample` 的那两条走 `◇X:值`，其余走 `┌获取X`。 */
function observedValue(values, def) {
  return def.sample ? observedSample(values, def.event) : observedField(values, def.event);
}

//: 分页总页数：正文取数收尾时上游打的两行之一（单条链接→串行跟随 / 多条→并发抓取）
const PAGES_RE = /^(?:◇本章总页数|◇并发解析正文,总页数)[:：](\d+)$/;

/**
 * 末段只在**正文不止一行、且与首段不同**时给：单行正文没有「末段」可看，首末相同
 * （整页重复同一句）时摆两遍是噪声。判据就这一处，渲染侧见到空串就不摆那一行。
 */
function lastLine(lines) {
  const last = lines.length > 1 ? lines[lines.length - 1] : "";
  return last === lines[0] ? "" : last.slice(0, 120);
}

/**
 * 正文的事实（只有 content 步有）：几个字、几页、首段与末段长什么样、分页链接有几条。
 *
 * **以事件流为准**：上游 `contentDebug` 走 `needSave=false`，正文全文就打在
 * `┌获取正文内容` 的下一行；`structured.content` 是引擎另算的一份样本（Kotlin 侧
 * 有上限）。两份不一致时以事件为准，并把「样本只到 N 字符」带出来——样本不许被
 * 读成全文（同上一条注释的纪律：截断要自报）。
 */
function contentFacts(values, structured) {
  const observed = observedField(values, "正文内容");
  const sample = text(structured && structured.content);
  const fullText = observed !== null && observed ? observed : sample;
  let pages = null;
  for (const line of values) {
    const hit = text(line).match(PAGES_RE);
    if (hit) {
      pages = Number(hit[1]);
      break;
    }
  }
  const links = text(observedField(values, "正文下一页链接"));
  // 首段与末段同取：分段页的末页混进导航/广告从首段看不出来（`…（本章完）` 类尾巴）
  const lines = fullText.split("\n").map((line) => line.trim()).filter(Boolean);
  return {
    hasText: !!fullText,
    chars: fullText.length,
    pages,
    firstLine: (lines[0] || "").slice(0, 120),
    lastLine: lastLine(lines),
    fullText,
    sampleChars: sample.length,
    nextLinks: links ? links.split(/[，,\s]+/).filter(Boolean) : [],
  };
}

// 每一步的字段表——**唯一一份**。四件事都从它派生：摘要字段（`structuredFields`）、
// 结果档键值表（`stepFieldTable`）、结果档条目表的列（`resultColumns`）、
// 落点表的逐列计数（`structuredList` 的 columns）。历史上这三件事各有平行表
// （事件表 / 结构化表 / 列表列），字段集已经漂过一次（列表列少了「字数」）。
//
// 每项：`key` = 引擎结构化结果里的字段名；`event` = 上游事件行的名字（`┌获取X` 的 X，
// `sample:true` 的是目录段的 `◇X:值`）；`label` = 给人看的中文名；`url` = 值是链接；
// `result` = 进结果档条目表的列（原型：搜索 / 发现只摆书名 / 作者 / 详情链接）。
// 字段集跟生产侧（Kotlin `StructuredResult`）对齐：列表项瘦身后没有 intro / cover_url。
export const STEP_FIELDS = {
  search: [
    { key: "name", event: "书名", label: "书名", result: true },
    { key: "author", event: "作者", label: "作者", result: true },
    { key: "kind", event: "分类", label: "分类" },
    { key: "word_count", event: "字数", label: "字数" },
    { key: "latest_chapter", event: "最新章节", label: "最新章节" },
    { key: "book_url", event: "详情页链接", label: "详情页", url: true, result: true },
  ],
  explore: [
    { key: "name", event: "书名", label: "书名", result: true },
    { key: "author", event: "作者", label: "作者", result: true },
    { key: "kind", event: "分类", label: "分类" },
    { key: "book_url", event: "详情页链接", label: "详情页", url: true, result: true },
  ],
  bookUrl: [
    { key: "name", event: "书名", label: "书名" },
    { key: "author", event: "作者", label: "作者" },
    { key: "kind", event: "分类", label: "分类" },
    { key: "word_count", event: "字数", label: "字数" },
    { key: "last_chapter", event: "最新章节", label: "最新章节" },
    { key: "intro", event: "简介", label: "简介" },
    { key: "cover_url", event: "封面链接", label: "封面", url: true },
    { key: "toc_url", event: "目录链接", label: "目录链接", url: true },
  ],
  toc: [
    { key: "chapter_name", event: "章节名称", label: "章节名", result: true, sample: true },
    { key: "chapter_url", event: "章节链接", label: "链接", url: true, result: true, sample: true },
  ],
  content: [
    { key: "chapter_name", event: "章节名称", label: "章节" },
    { key: "content", event: "正文内容", label: "正文样本" },
  ],
};

/** 结果档条目表的列：只摆 `result` 标了的字段，其余留给键值表与摘要。 */
export function resultColumns(name) {
  return (STEP_FIELDS[text(name)] || [])
    .filter((def) => def.result === true)
    .map(({ key, label }) => ({ key, label }));
}

/**
 * 结构化结果里的**样本条目**：列表步是 `items[0]`、目录是 `chapters[0]`（只有名称时退回
 * `chapter_list[0]`）、单本步就是 structured 自身。
 */
function structuredItem(structured) {
  if (Array.isArray(structured.chapters) && structured.chapters.length) {
    return structured.chapters[0];
  }
  if (Array.isArray(structured.chapter_list) && structured.chapter_list.length) {
    return { chapter_name: text(structured.chapter_list[0]) };
  }
  const item = Array.isArray(structured.items) ? structured.items[0] : structured;
  return item && typeof item === "object" ? item : null;
}

/** 结构化条目 → 摘要字段。值为空/缺失的条目照旧省略，不造「未取到」。 */
function structuredFields(name, structured) {
  const defs = STEP_FIELDS[name];
  if (!defs) return [];
  const item = structuredItem(structured);
  if (!item) return [];
  return defs.map(({ key, label, url }) => {
    const value = text(item[key]);
    if (!value) return null; // 引擎取到的就是空，与事件里单独一行 └ 同义
    return url === true ? { label, value, url } : { label, value };
  }).filter(Boolean);
}

/**
 * 这一步**该有的字段**逐个摆出来（含引擎给成空的）：右栏「结果」档的键值表与
 * 「取到 k / n 个字段」的那半句都要 n 这个分母，而 `structuredFields` 只回非空的那些。
 *
 * 字段集由 `STEP_FIELDS` 定（引擎按同一套解出来的）——**只有拿到 structured 才给表**：
 * 没有 structured（老结果 / 非本机结果）时，那是「没读到引擎的字段集」，不是「字段全是空的」
 * （读不到 ≠ 没有），那种情形返回 null，由调用侧回落事件行里记到的值。引擎**没给这个键**
 * 也不摆那一行（那是这一步不该有它，不是取到空）。
 */
export function stepFieldTable(step = {}) {
  const structured = step.structured && typeof step.structured === "object"
    ? step.structured : null;
  const defs = structured ? STEP_FIELDS[text(step.name)] : null;
  if (!defs) return null;
  const item = structuredItem(structured);
  if (!item) return null;
  return defs.filter((def) => def.key in item)
    .map(({ key, value }) => ({ key, value: text(item[key]) }));
}

// 完整列表材料：structured.items（搜索/发现）与目录的 chapters / chapter_list 是引擎同一
// 解析器算出的完整条目（Kotlin LIST_LIMIT 上限 20）——摘要只显示首条，全量在这里给。
/**
 * structured 里的完整列表 → `{columns, rows, total, truncated}`，没有可显示的列表
 * 返回 null（正文样本、详情字段已进摘要，不重复）。`columns` 只含这条结果**真有的键**
 * （按实际条目取交集）：引擎没给的字段列出来会让「逐列计数」凭空多一个 0（读不到 ≠ 没有）。
 * truncated = 引擎侧条数超过 20 上限（total 是解析出的完整数，与摘要共用一个来源）。
 */
export function structuredList(step = {}) {
  const name = text(step.name);
  const structured = step.structured && typeof step.structured === "object"
    ? step.structured : null;
  const defs = structured ? STEP_FIELDS[name] : null;
  if (!defs) return null;
  const rows = listRows(structured);
  if (!rows.length) return null;
  return {
    columns: defs.filter((def) => def.key in rows[0]).map(({ key, label }) => ({ key, label })),
    rows,
    total: Number.isFinite(structured.total) ? structured.total : null,
    truncated: structured.truncated === true,
  };
}

/** 列表条目（全部取值已 trim）：目录优先用带链接的 `chapters`，其余步用 `items`。 */
function listRows(structured) {
  if (Array.isArray(structured.chapters) && structured.chapters.length) {
    return structured.chapters.map((c) => ({
      chapter_name: text(c && c.chapter_name),
      chapter_url: text(c && c.chapter_url),
    }));
  }
  if (Array.isArray(structured.chapter_list) && structured.chapter_list.length) {
    return structured.chapter_list.map((item) => ({ chapter_name: text(item) }));
  }
  if (!Array.isArray(structured.items) || !structured.items.length) return [];
  return structured.items.map((item) =>
    Object.fromEntries(Object.keys(item || {}).map((key) => [key, text(item[key])])));
}

export function stepResult(step = {}) {
  const name = text(step.name);
  const values = Array.isArray(step.values) ? step.values : [];
  const structured = step.structured && typeof step.structured === "object"
    ? step.structured : null;
  // 条数：structured.total 是引擎解析出的完整结果数；没有才回落事件里的 ◇ 行
  const total = structured && Number.isFinite(structured.total)
    ? structured.total
    : (["search", "explore", "toc"].includes(name) ? observedCount(name, values) : null);
  const fields = structured
    ? structuredFields(name, structured)
    : (STEP_FIELDS[name] || []).map((def) => {
      const value = observedValue(values, def);
      if (value === null) return null; // 事件里没记
      return def.url === true
        ? { label: def.label, value, url: true }
        : { label: def.label, value };
    }).filter(Boolean);
  return {
    name,
    total,
    totalLabel: name === "toc" ? "目录总数" : "书籍总数",
    fields,
    // 正文的产出是**一次提取的结果**（几个字、几页、首段），字段值只是输入面那一侧
    content: name === "content" ? contentFacts(values, structured) : null,
    reason: text(step.reason || (step.verdict === "fail" ? step.detail : "")),
    verdict: text(step.verdict) || "unknown",
  };
}
