import assert from "node:assert/strict";
import test from "node:test";
import { stepResult } from "./debugStepResult.js";
import { stepResultView } from "./stepResultView.js";

test("search shows observed total and first-book fields, not event-line count or search URL", () => {
  const actual = stepResult({ name: "search", verdict: "pass", url: "https://site/search?q=x", values: [
    "⇒开始搜索关键字:x", "┌获取书籍列表", "└列表大小:20",
    "┌获取书名", "└甲书", "┌获取作者", "└乙",
    "┌获取字数", "└120万", "◇书籍总数:20", "︽搜索页解析完成",
  ] });
  assert.equal(actual.total, 20);
  assert.deepEqual(actual.fields, [
    { label: "书名", value: "甲书" },
    { label: "作者", value: "乙" },
    { label: "字数", value: "120万" },
  ]);
});

test("multi-line values concatenate and a lone └ is an explicit empty", () => {
  const actual = stepResult({ name: "content", values: [
    "┌获取正文内容", "└", "　　《甲》第一段", "第二段",
  ] });
  assert.deepEqual(actual.fields, [{ label: "正文样本", value: "《甲》第一段\n第二段" }]);
});

test("structured result wins over event parsing; full book list totals replace ◇ lines", () => {
  const actual = stepResult({ name: "search", verdict: "pass", values: [
    "◇书籍总数:20",
  ], structured: {
    total: 20, truncated: false, items: [
      { name: "甲书", author: "作者A", kind: "都市", word_count: "120万",
        latest_chapter: "第10章", book_url: "/book/1" },
    ],
  } });
  assert.equal(actual.total, 20);
  const labels = Object.fromEntries(actual.fields.map((f) => [f.label, f.value]));
  assert.equal(labels["书名"], "甲书");
  assert.deepEqual(actual.fields.filter((f) => f.url).map((f) => f.label),
    ["详情页"]);
});

test("no structured falls back to event-line parsing as before", () => {
  const actual = stepResult({ name: "search", verdict: "pass", url: "https://site/s", values: [
    "┌获取书名", "└甲书", "◇书籍总数:20",
  ] });
  assert.equal(actual.total, 20);
  assert.deepEqual(actual.fields.map((f) => f.label), ["书名"]);
});

test("missing observations are omitted entirely, with the real error retained", () => {
  const actual = stepResult({ name: "search", verdict: "fail", reason: "搜索请求失败", values: ["⇒开始搜索"] });
  assert.equal(actual.total, null);
  assert.deepEqual(actual.fields, []);
  assert.equal(actual.reason, "搜索请求失败");
});

test("content facts come from the event stream: chars, first line, pages, next-page links", () => {
  const actual = stepResult({
    name: "content",
    values: [
      "┌获取章节名称", "└第 1 章",
      "┌获取正文内容", "└", "　　第一段正文", "第二段正文",
      "┌获取正文下一页链接", "└https://s/2.html，https://s/3.html",
      "◇本章总页数:3", "︽正文页解析完成",
    ],
  });
  assert.equal(actual.content.hasText, true);
  assert.equal(actual.content.chars, "第一段正文\n第二段正文".length);
  assert.equal(actual.content.firstLine, "第一段正文");
  assert.equal(actual.content.pages, 3);
  assert.deepEqual(actual.content.nextLinks,
    ["https://s/2.html", "https://s/3.html"]);
  // 其它步没有这份事实：正文的产出不冒充别步的
  assert.equal(stepResult({ name: "toc", values: ["◇目录总数:3"] }).content, null);
});

test("content prefers the event text over the engine sample, and says when it is a sample", () => {
  const sample = "甲".repeat(20);
  const fromEvents = stepResult({
    name: "content", values: ["┌获取正文内容", "└", "甲".repeat(30)],
    structured: { content: sample },
  });
  assert.equal(fromEvents.content.chars, 30);
  assert.equal(fromEvents.content.sampleChars, 20);
  assert.ok(fromEvents.content.sampleChars < fromEvents.content.chars);

  // 事件里没记正文（连 App 之外的情形）才回落样本：它**就是**样本，不许被读成全文
  const onlySample = stepResult({
    name: "content", values: ["︽正文页解析完成"], structured: { content: sample },
  });
  assert.equal(onlySample.content.hasText, true);
  assert.equal(onlySample.content.chars, 20);
  assert.equal(onlySample.content.pages, null);
});

test("detail step exposes the fields BookInfo records; toc samples come from ◇ lines", () => {
  const detail = stepResult({ name: "bookUrl", url: "https://site/book/1", values: [
    "┌获取书名", "└甲", "┌获取简介", "└\n多行简介", "┌获取封面链接", "└/img/a.jpg",
    "┌获取目录链接", "└/book/1",
  ] });
  assert.deepEqual(detail.fields, [
    { label: "书名", value: "甲" },
    { label: "简介", value: "多行简介" },
    { label: "封面", value: "/img/a.jpg", url: true },
    { label: "目录链接", value: "/book/1", url: true },
  ]);
  const toc = stepResult({ name: "toc", values: ["◇目录总数:108", "◇章节名称:第1页"] });
  assert.equal(toc.total, 108);
  // 目录段的样本记在 `◇章节名称:` 这一行（`┌获取章节名称` 是正文段的）——旧口径读不到，
  // 等于目录步在连 App 通道永远空白
  assert.deepEqual(toc.fields, [{ label: "章节名", value: "第1页" }]);
});

test("list step renders first three + last with a gap row and a per-column tally", () => {
  const items = Array.from({ length: 12 }, (_, i) => ({
    name: `书${i + 1}`, author: `作者${i + 1}`, kind: "都市",
    latest_chapter: `第${i + 1}章`, book_url: "",
  }));
  const view = stepResultView({
    name: "search", verdict: "fail", reason: "详情链接为空",
    structured: { total: 199, truncated: true, items },
  });
  // 条目表只摆原型那三列：书名 / 作者 / 详情链接
  assert.deepEqual(view.subject.columns.map((c) => c.label), ["书名", "作者", "详情页"]);
  assert.deepEqual(view.subject.rows.map((r) => r.name || r.__gap),
    ["书1", "书2", "书3", 8, "书12"]);        // 中间的 8 条不列，但「末条」不许读成下一条
  // 表尾量数的是引擎给的全部条目：那三条样本都有值，不代表这一列取到了
  assert.deepEqual(view.columnTotals.map((c) => c.text), ["12", "12", "0"]);
  assert.deepEqual(view.columnTotals.map((c) => c.bad), [false, false, true]);
  assert.equal(view.foot, "前 3 条 + 末条 / 共 199 条");
  assert.deepEqual(view.scale, { strong: "199 条", rest: "书目" });
  assert.deepEqual(view.verdictTag, { label: "失败", type: "danger" });

  // 正好 4 条时末条一样要摆（曾经把它吞掉：表体 3 行、表尾说 4 条）
  const four = stepResultView({
    name: "search", structured: { total: 4, items: items.slice(0, 4) },
  });
  assert.deepEqual(four.subject.rows.map((r) => r.name || r.__gap),
    ["书1", "书2", "书3", "书4"]);
});

test("toc list goes by chapter name + link when the engine returns chapters", () => {
  const view = stepResultView({
    name: "toc", verdict: "pass",
    structured: {
      total: 199, truncated: true,
      chapter_list: ["第1章", "第2章", "第3章", "第199章"],
      chapters: [
        { chapter_name: "第1章", chapter_url: "/c/1" },
        { chapter_name: "第2章", chapter_url: "/c/2" },
        { chapter_name: "第3章", chapter_url: "/c/3" },
        { chapter_name: "第199章", chapter_url: "" },
      ],
    },
  });
  assert.deepEqual(view.subject.columns.map((c) => c.label), ["章节名", "链接"]);
  assert.deepEqual(view.columnTotals.map((c) => c.text), ["4", "3"]);
  assert.deepEqual(view.columnTotals.map((c) => c.bad), [false, false]);
  assert.deepEqual(view.scale, { strong: "199 章", rest: "" });
  assert.equal(view.foot, "前 3 条 + 末条 / 共 199 条");
});

test("detail step lists every field it should have, missing ones counted and marked", () => {
  const structured = {
    name: "甲书", author: "作者A", kind: "都市", word_count: "120万",
    last_chapter: "第10章", intro: "", cover_url: "/img/a.jpg", toc_url: "/book/1",
  };
  const view = stepResultView({ name: "bookUrl", verdict: "pass", structured });
  assert.equal(view.subject.kind, "pairs");
  assert.equal(view.subject.items.length, 8);   // 含引擎给成空的那一格
  assert.equal(view.subject.items.find((i) => i.key === "intro").value, "");
  assert.deepEqual(view.totals, ["取到 7 / 8 个字段"]);
  assert.deepEqual(view.scale, { strong: "7/8", rest: "字段" });

  // 没有 structured（连 App 通道）：只有事件里记到的值，那时**不给分母**
  const fallback = stepResultView({
    name: "bookUrl", values: ["┌获取书名", "└甲"],
  });
  assert.deepEqual(fallback.subject.items, [{ key: "name", value: "甲" }]);
  assert.deepEqual(fallback.totals, ["取到 1 个字段"]);
  assert.equal(fallback.scale, null);
});

test("content step shows first and last paragraph, pages, and only tells what it observed", () => {
  const view = stepResultView({
    name: "content", verdict: "pass",
    values: [
      "┌获取正文内容", "└", "　　第一段正文", "第二段正文",
      "┌获取正文下一页链接", "└https://s/2.html，https://s/3.html",
      "◇本章总页数:3",
    ],
    structured: { content: "甲".repeat(8) },
  });
  assert.deepEqual(view.subject, { kind: "text", first: "第一段正文", last: "第二段正文" });
  assert.deepEqual(view.scale, { strong: "3 页", rest: "11 字符" });
  assert.deepEqual(view.totals, ["下一页 2 条", "引擎样本只到 8 字符"]);
  assert.deepEqual(view.verdictTag, { label: "通过", type: "success" });

  // 单行正文没有「末段」：那一行就不摆（判据在 utils，不留给渲染侧再判一次）
  const single = stepResultView({ name: "content", values: ["┌获取正文内容", "└", "只有一段"] });
  assert.deepEqual(single.subject, { kind: "text", first: "只有一段", last: "" });

  // 没跑过的步骤不给判定芯片：「无法判定」会被读成「跑过但判不出来」
  const untouched = stepResultView({ name: "content" });
  assert.equal(untouched.verdictTag, null);
  assert.equal(untouched.scale, null);
  assert.deepEqual(untouched.totals, []);
});
