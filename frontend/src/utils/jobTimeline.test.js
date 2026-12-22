import test from "node:test";
import assert from "node:assert/strict";
import { formatTimelineEvent, formatFailureLine, groupTimelineLines } from "./jobTimeline.js";

const J = (entity, to, data = {}, stage = "") => ({ entity, to, data, stage });

test("状态事件按实体/to 取词", () => {
  assert.equal(formatTimelineEvent(J("job", "running", { keyword: "我" })).text, "开始生成：关键词「我」");
  assert.equal(formatTimelineEvent(J("job", "done", { count: 75, cost_sec: 600 })).text,
               "校验完成：共 75 条 · 600 秒");
  assert.equal(formatTimelineEvent(J("stage", "failed", { reason: "x" }, "content")).text,
               "正文 · 没过：x");
  assert.equal(formatTimelineEvent(J("material", "rendered", {}, "content")).tone, "info");
  assert.equal(formatTimelineEvent(J("chunk", "failed", { index: 1, reason: "x" })).tone, "error");
  assert.equal(formatTimelineEvent(
    J("engine", "stage", { status: "done", cost_sec: 10.79 }, "daemon_request"),
  ).text, "引擎：常驻引擎校验 · 10.79 秒");
  assert.equal(formatTimelineEvent(J("engine", "stage", { cost_sec: 2 }, "queue_wait")).text,
               "引擎：等待空闲引擎 · 2 秒");
  assert.equal(formatTimelineEvent(
    J("repair", "done", { applied: true }, "toc"),
  ).text, "目录 · 自动修复通过引擎复核");
});

test("失败源一行：名字优先、理由收尾", () => {
  assert.deepEqual(
    formatFailureLine({ name: "甲", url: "https://a.com", state: "no_result", reason: "搜索为空" }),
    { title: "甲", detail: "（no_result）搜索为空" });
});

test("事件流按块归组", () => {
  const grouped = groupTimelineLines([
    { seq: 1, entity: "job", to: "running", text: "开始校验", tone: "info" },
    { seq: 2, entity: "chunk", to: "running", index: 0, text: "第 1 块", tone: "info" },
    { seq: 3, entity: "chunk", to: "done", index: 0, text: "第 1 块", tone: "info" },
  ]);
  assert.deepEqual(grouped.map((g) => g.depth), [0, 0, 1]);
});

test("调试任务的 job.done 不套生成文案", () => {
  const got = formatTimelineEvent(
    { entity: "job", to: "done", data: { code: 3, cost_sec: 31.2 } },
    { jobKind: "jvm_debug" },
  );
  assert.equal(got.text, "调试结束：超时（已收到部分结果） · 31.2 秒");
  assert.notEqual(got.text, "生成完成：四段全部通过");
});
