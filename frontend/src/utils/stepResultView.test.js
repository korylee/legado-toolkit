import test from "node:test";
import assert from "node:assert/strict";
import { stepResultView } from "./stepResultView.js";

test("stepResultView 归一化重定向事实，缺省或畸形时不造假", () => {
  const view = stepResultView({
    name: "bookUrl", verdict: "pass",
    structured: { name: "甲书" },
    redirect: { code: 302, to: " https://www.cn.baozimh.org/book/1 " },
  });
  assert.deepEqual(view.redirect, {
    code: 302, to: "https://www.cn.baozimh.org/book/1",
  });
  assert.equal(stepResultView({ name: "bookUrl", verdict: "pass" }).redirect, null);
  assert.equal(stepResultView({ name: "bookUrl",
    redirect: { code: 0, to: "  " } }).redirect, null);
});
