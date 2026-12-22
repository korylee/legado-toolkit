import test from "node:test";
import assert from "node:assert/strict";
import { createSourceWorkspace } from "./useSourceWorkspace.js";

const source = { bookSourceUrl: "https://example.com", ruleSearch: { bookList: ".item" } };

test("workspace opens a saved source with a clean draft", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ source, origin: "list" });
  assert.equal(workspace.dirty.value, false);
  assert.equal(workspace.state.source.bookSourceUrl, source.bookSourceUrl);
});

test("workspace marks editor handoff as dirty draft", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ source, origin: "editor", draft: true });
  assert.equal(workspace.dirty.value, true);
  // 脏着试关：被拦下（返回 false，由壳组件去问用户）
  assert.equal(workspace.requestClose(), false);
  // **但不能顺手把抽屉关掉，也不能留下无人消费的「待确认」标记**——
  // 曾经设过 closePending 而没有消费者，结果是点关闭什么都没发生、也没有提示
  assert.equal(workspace.state.visible, true);
  assert.equal("closePending" in workspace.state, false);
});

test("干净时请求关闭直接关上", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ source, origin: "list" });
  assert.equal(workspace.requestClose(), true);
  assert.equal(workspace.state.visible, false);
});

test("workspace revisions and save baseline are explicit", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ source });
  const revision = workspace.state.draftRevision;
  workspace.updateDraft({ ...source, ruleSearch: { bookList: ".new" } });
  assert.equal(workspace.state.draftRevision, revision + 1);
  assert.equal(workspace.dirty.value, true);
  workspace.markSaved(workspace.state.source);
  assert.equal(workspace.dirty.value, false);
});

test("workspace discard restores the base snapshot", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ source });
  workspace.updateDraft({ ...source, bookSourceName: "changed" });
  workspace.discard();
  assert.equal(workspace.state.source.bookSourceName, undefined);
  assert.equal(workspace.dirty.value, false);
});

test("新建源在填 URL 之前不能跑整链；列表直达可以", () => {
  const workspace = createSourceWorkspace();
  // 新建：没有源、也没有 URL —— 跑整链没有可跑的目标
  workspace.open({ origin: "list", source: null, sourceUrl: "" });
  assert.equal(workspace.canDebug.value, false);
  // 列表直达：源对象是异步加载的，只有 URL —— 不能因为 source 还是 null 就拦掉
  workspace.open({ origin: "list", sourceUrl: "https://example.com" });
  assert.equal(workspace.canDebug.value, true);
  // 编辑草稿带着 URL：可以跑
  workspace.open({ origin: "editor", source, draft: true });
  assert.equal(workspace.canDebug.value, true);
});

test("replaceSource 落位为干净基线，不动修订计数", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ origin: "list", sourceUrl: "https://example.com" });
  const revision = workspace.state.draftRevision;
  workspace.replaceSource(source);
  assert.equal(workspace.dirty.value, false);
  assert.equal(workspace.state.draftRevision, revision);
  assert.equal(workspace.state.savedUrl, "https://example.com");
  // 编辑一下就脏
  workspace.updateDraft({ ...source, bookSourceName: "changed" });
  assert.equal(workspace.dirty.value, true);
});

test("另存为腾空草稿地址，取消还原；保存后落新基线", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ origin: "list", sourceUrl: "https://example.com" });
  workspace.replaceSource(source);
  workspace.startSaveAs();
  assert.equal(workspace.state.saveAsMode, true);
  assert.equal(workspace.state.source.bookSourceUrl, "");
  assert.equal(workspace.state.savedUrl, "https://example.com");
  // 地址空了就进不了调试（另存必须先填新地址）
  assert.equal(workspace.canDebug.value, false);
  workspace.cancelSaveAs();
  assert.equal(workspace.state.saveAsMode, false);
  assert.equal(workspace.state.source.bookSourceUrl, "https://example.com");
  // 保存把另存态一并收掉，基线换到新地址
  workspace.startSaveAs();
  workspace.updateDraft({ ...source, bookSourceUrl: "https://other.com" });
  workspace.markSaved(workspace.state.source);
  assert.equal(workspace.state.saveAsMode, false);
  assert.equal(workspace.state.savedUrl, "https://other.com");
  assert.equal(workspace.dirty.value, false);
});

test("助手事务支持撤销重做，手动改字段只撤掉该字段的高亮", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ source });
  workspace.commit(
    { ...source, ruleSearch: { bookList: ".new" } },
    { changes: [{ path: "ruleSearch.bookList" }, { path: "ruleToc.chapterList" }],
      step: "search" },
  );
  workspace.commit(
    { ...source, ruleSearch: { bookList: ".newer" } },
    { changes: [{ path: "ruleSearch.bookList" }], step: "search" },
  );
  assert.equal(workspace.state.history.undoDepth, 2);
  assert.deepEqual(workspace.state.assistantChanged, ["ruleSearch.bookList"]);
  workspace.ackField("ruleSearch.bookList");
  assert.deepEqual(workspace.state.assistantChanged, []);

  // 后进先出：撤销最近一次后，上一条改动的高亮与记录仍在
  const last = workspace.undo();
  assert.equal(last.ruleSearch.bookList, ".new");
  assert.equal(workspace.state.source.ruleSearch.bookList, ".new");
  assert.deepEqual(workspace.state.assistantChanged,
                   ["ruleSearch.bookList", "ruleToc.chapterList"]);
  assert.equal(workspace.state.history.redoDepth, 1);
  const redo = workspace.redo();
  assert.equal(redo.ruleSearch.bookList, ".newer");
  assert.deepEqual(workspace.state.assistantChanged, ["ruleSearch.bookList"]);

  workspace.undo();
  workspace.undo();
  assert.equal(workspace.undo(), null);
  assert.equal(workspace.state.source.ruleSearch.bookList, ".item");
  assert.deepEqual(workspace.state.assistantChanged, []);
});

test("事务栈上限 5 条，保存后清空撤销与重做", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ source });
  for (let i = 1; i <= 7; i += 1) {
    workspace.commit({ ...source, ruleSearch: { bookList: `.v${i}` } },
                     { changes: [{ path: "ruleSearch.bookList" }], step: "search" });
  }
  assert.equal(workspace.state.history.undoDepth, 5);
  assert.equal(workspace.undo().ruleSearch.bookList, ".v6");
  assert.equal(workspace.state.history.redoDepth, 1);
  workspace.markSaved(workspace.state.source);
  assert.equal(workspace.state.history.undoDepth, 0);
  assert.equal(workspace.state.history.redoDepth, 0);
  assert.equal(workspace.canUndo.value, false);
});

test("setUserTags 去重去空", () => {
  const workspace = createSourceWorkspace();
  workspace.setUserTags(["精排", "精排", "", "  跟读  "]);
  assert.deepEqual(workspace.state.userTags, ["精排", "跟读"]);
});

test("settleDraft 只对齐修订，不带保存语义（另存态不能被播种清掉）", () => {
  const workspace = createSourceWorkspace();
  workspace.open({ origin: "list", sourceUrl: "https://example.com" });
  workspace.replaceSource(source);
  workspace.startSaveAs();
  // 编辑器重新播种外部替换过的草稿：基线对齐，但另存态与基线地址必须原样保留——
  // 它们只属于「落库」这件事（markSaved），否则另存按钮消失、快速生成页签回来
  workspace.updateDraft({ ...source, bookSourceName: "renamed" });
  workspace.settleDraft();
  assert.equal(workspace.dirty.value, false);
  assert.equal(workspace.state.saveAsMode, true);
  assert.equal(workspace.state.savedUrl, "https://example.com");
  // 只有保存才收掉另存态、换基线地址
  workspace.markSaved({ ...source, bookSourceName: "renamed", bookSourceUrl: "https://other.com" });
  assert.equal(workspace.state.saveAsMode, false);
  assert.equal(workspace.state.savedUrl, "https://other.com");
});
