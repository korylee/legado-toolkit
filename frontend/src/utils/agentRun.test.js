import assert from "node:assert/strict";
import test from "node:test";
import { agentEventLine, foldAgentFields, resultAgentFields } from "./agentRun.js";

const E = (entity, to, data = {}, field = "", stage = "") => ({ entity, to, data, field, stage });

test("逐字段四态按 entity/to 归并", () => {
  const rows = foldAgentFields([
    E("ai_call", "running", { fields: [] }, "", "bookUrl"),
    E("candidate", "tried", { ok: false, error: "没选中" }, "name"),
    E("candidate", "tried", { ok: true, count: 1 }, "name"),
    E("candidate", "accepted", { count: 1, rule: "h2@text" }, "name"),
    E("ai_call", "failed", { reason: "模型没有给出该字段的候选" }, "author"),
  ], ["name", "author", "cover_url"]);
  // 快验通过≠引擎验收：事件 accepted 没带 state 时一律算未验证（AGENTS #3）。
  assert.deepEqual(rows.map((r) => [r.field, r.state]), [
    ["name", "unverified"], ["author", "pending"], ["cover_url", "pending"],
  ]);
  assert.equal(rows[0].count, 1);
});

test("状态事件取词", () => {
  assert.match(agentEventLine(E("ai_call", "running", { fields: ["name"] }, "", "bookUrl")).text,
               /AI 补全开始/);
  assert.match(agentEventLine(E("candidate", "tried", { ok: false, error: "0 条" }, "name")).text,
               /取不到/);
  assert.equal(agentEventLine(E("ai_call", "done", { written: 1, model_calls: 1, rule_tries: 1 })).tone, "info");
});

test("结果体兜底仍可用", () => {
  const rows = resultAgentFields({ fields: [
    { field: "name", rule: "h1@text", state: "verified", count: 2 },
  ] }, ["name"]);
  assert.equal(rows[0].state, "verified");
  assert.equal(rows[0].count, 2);
});

test("结果体有、事件里没 candidate 的字段（如 content）仍要显示规则", async () => {
  const { mergeResultRows } = await import("./agentRun.js");
  const rows = mergeResultRows(
    [{ entity: "ai_call", to: "running", data: { fields: ["webJs", "content"] } }],
    { fields: [{ field: "content", rule: "@js:result", state: "unverified" }] },
    ["webJs", "content"],
  );
  const content = rows.find((r) => r.field === "content");
  assert.equal(content.state, "unverified");
  assert.equal(content.rule, "@js:result");
});
