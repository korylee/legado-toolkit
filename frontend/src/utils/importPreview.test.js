import test from "node:test";
import assert from "node:assert/strict";
import {
  importResultSummary,
  importStatusLabel,
  importStatusType,
} from "./importPreview.js";

test("导入状态词表：认识的取中文，不认识的透出「未知」", () => {
  assert.equal(importStatusLabel("new"), "新增");
  assert.equal(importStatusLabel("conflict"), "规则冲突");
  assert.equal(importStatusLabel("weird"), "未知");
});

test("导入状态配色：新增为成功，冲突与无效为警告", () => {
  assert.equal(importStatusType("new"), "success");
  assert.equal(importStatusType("conflict"), "warning");
  assert.equal(importStatusType("invalid"), "warning");
  assert.equal(importStatusType("duplicate"), "info");
});

test("导入结果提示：四个计数都在一句话里，缺省计为 0", () => {
  assert.equal(
    importResultSummary({ new_count: 2, updated_count: 1, duplicate_count: 3, conflict_count: 0 }),
    "新增 2 / 更新 1 / 重复 3 / 冲突 0",
  );
  assert.equal(
    importResultSummary({ new_count: 0, duplicate_count: 1, conflict_count: 0 }),
    "新增 0 / 更新 0 / 重复 1 / 冲突 0",
  );
});
