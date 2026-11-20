import assert from "node:assert/strict";
import test from "node:test";

import { firstNextDebugAction, nextDebugAction } from "./debugNextAction.js";

test("unknown 动态层给出本机缺口诊断动作", () => {
  const result = nextDebugAction(
    { name: "content", verdict: "unknown" },
    { channel: "jvm", layer: "L3" },
  );
  assert.deepEqual(result, {
    kind: "diagnosis",
    label: "查看本机缺口",
    reason: "本机引擎尚未取得渲染、解密或脚本执行后的运行时材料",
  });
  // 拿不到步骤名时只说动作本身，不编一个代词
  const unnamed = nextDebugAction({ name: "x_unknown_step", verdict: "fail" });
  assert.deepEqual(unnamed, { kind: "workbench", label: "看结果" });
});

test("unknown 没有层级证据时给看该步结果的入口", () => {
  assert.deepEqual(
    nextDebugAction({ name: "content", verdict: "unknown" }, { channel: "jvm" }),
    { kind: "workbench", label: "看正文的结果" },
  );
});

test("fail、过期和带附注的通过各有动作，名字里带当前步骤", () => {
  assert.deepEqual(nextDebugAction({ name: "bookUrl", verdict: "fail" }),
    { kind: "workbench", label: "看详情的结果" });
  assert.deepEqual(nextDebugAction({ name: "content", verdict: "pass" }, { stale: true }),
    { kind: "rerun", label: "调试正文" });
  assert.deepEqual(nextDebugAction({ name: "toc", verdict: "pass", has_notes: true }),
    { kind: "workbench", label: "看目录的结果" });
});

test("汇总动作带回第一个需要处理的步骤", () => {
  const result = firstNextDebugAction([
    { name: "search", verdict: "pass" },
    { name: "content", verdict: "unknown" },
  ]);
  assert.equal(result.step.name, "content");
  assert.equal(result.action.label, "看正文的结果");
});