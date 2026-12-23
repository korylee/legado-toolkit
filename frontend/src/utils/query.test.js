import test from "node:test";
import assert from "node:assert/strict";
import { toQuery } from "./query.js";

test("查询串：空值不进串，数组按重复键展开", () => {
  assert.equal(toQuery({ a: 1, b: "", c: null, d: undefined }), "a=1");
  assert.equal(toQuery({ tag: ["x", "y"], type: 2 }), "tag=x&tag=y&type=2");
  assert.equal(toQuery({ tag: ["x", "", null] }), "tag=x");
  assert.equal(toQuery({}), "");
  assert.equal(toQuery(null), "");
});
