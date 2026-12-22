import assert from "node:assert/strict";
import test from "node:test";
import {
  applyPatchesToSource,
  assistantProgress,
  normalizeSourceUrl,
  repairResultChanges,
} from "./assistant.js";

test("assistantProgress 把阶段事件折成进度行，终态收尾", () => {
  const events = [
    { entity: "assistant", to: "running", data: { code: "starting" } },
    { entity: "assistant", to: "running", data: { code: "verifying", attempt: 2 } },
    { entity: "assistant", to: "failed", data: { reason: "x" } },
  ];
  const rows = assistantProgress(events, "failed");
  assert.deepEqual(rows.map((r) => [r.label, r.state]), [
    ["准备中", "done"],
    ["引擎验收", "done"],
    ["未通过", "failed"],
  ]);
});

test("applyPatchesToSource 按点分路径写副本，不改入参", () => {
  const source = { ruleSearch: { name: ".old" } };
  const out = applyPatchesToSource(source, [
    { path: "ruleSearch.bookList", after: ".item" },
    { path: "ruleToc.chapterList", after: "a@href" },
  ]);
  assert.deepEqual(out, {
    ruleSearch: { name: ".old", bookList: ".item" },
    ruleToc: { chapterList: "a@href" },
  });
  assert.equal(source.ruleSearch.bookList, undefined);
  assert.equal(source.ruleToc, undefined);
});

test("repairResultChanges 统一补丁形状，URL 归一与后端同口径", () => {
  assert.deepEqual(repairResultChanges([
    { path: "ruleSearch.bookList", before: "", after: ".item" },
    { path: "  " },
  ]), [{ path: "ruleSearch.bookList", before: "", after: ".item", kind: "update" }]);
  assert.equal(normalizeSourceUrl(" HTTPS://Example.com/Path/ "),
               "https://example.com/path");
});
