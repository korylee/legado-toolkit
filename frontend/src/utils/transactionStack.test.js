import test from "node:test";
import assert from "node:assert/strict";
import { createTransactionStack } from "./transactionStack.js";

test("事务栈按后进先出撤销与重做，新提交清空 redo", () => {
  const history = createTransactionStack(5);
  history.commit("A", "B", { label: "one" });
  history.commit("B", "C", { label: "two" });
  assert.equal(history.undoDepth, 2);

  assert.deepEqual(history.undo(), { value: "B", meta: { label: "two" } });
  assert.equal(history.redoDepth, 1);
  assert.deepEqual(history.redo(), { value: "C", meta: { label: "two" } });
  assert.equal(history.lastUndo.meta.label, "two");

  history.undo();
  history.commit("B", "D", { label: "three" });
  assert.equal(history.canRedo, false);
  assert.equal(history.redoDepth, 0);
});

test("事务栈超过上限丢最旧记录，清空后不能撤销或重做", () => {
  const history = createTransactionStack(5);
  for (let i = 0; i < 7; i += 1) history.commit(i, i + 1, { i });
  assert.equal(history.undoDepth, 5);
  assert.equal(history.lastUndo.meta.i, 6);
  // 最旧剩下的是 i=2 的事务（0、1 被丢弃）
  for (let i = 0; i < 5; i += 1) history.undo();
  assert.equal(history.undo(), null);
  assert.equal(history.canUndo, false);
  assert.equal(history.canRedo, true);
  history.clear();
  assert.equal(history.canRedo, false);
});
