import assert from "node:assert/strict";
import test from "node:test";

import { selectorSearchTerm } from "./ruleSelector.js";

test("selector search term: takes the searchable token, skips non-selectors", () => {
  assert.equal(selectorSearchTerm("class.content"), "content");
  assert.equal(selectorSearchTerm("id.nr1@tag.p@html"), "nr1");
  assert.equal(selectorSearchTerm("class.book-list@tag.li"), "book-list");
  assert.equal(selectorSearchTerm("class.mulu@tag.a@text##广告"), "mulu");
  // 不是选择器 / 太短 / 空：返回空串（调用侧据此不跳转）
  assert.equal(selectorSearchTerm("<js>result</js>"), "");
  assert.equal(selectorSearchTerm("$.data.list"), "");
  assert.equal(selectorSearchTerm("tag.p"), "");
  assert.equal(selectorSearchTerm(""), "");
});
