import { computed, reactive, readonly } from "vue";
import { createTransactionStack } from "../utils/transactionStack.js";

export const SOURCE_WORKSPACE_KEY = Symbol("source-workspace");

function clone(value) {
  return value == null ? value : JSON.parse(JSON.stringify(value));
}

export function createSourceWorkspace() {
  const state = reactive({
    visible: false,
    origin: "list",
    source: null,
    baseSnapshot: null,
    sourceUrl: "",
    draftRevision: 0,
    savedRevision: 0,
    savedAt: 0,
    //: 草稿的伴随状态。保存动作在壳顶栏（唯一出口），两个编辑器都要读写同一份
    userTags: [],
    statusLocked: false,
    saveAsMode: false,
    //: 已持久化基线的 URL。空 = 草稿还没落过库（新建 / 生成的候选源）——
    //: 另存为入口、保存前的 exists 探测、编辑态「源地址可否改」都以它为基准
    savedUrl: "",
    loading: false,
    //: **调试材料**：最近一次调试的页面与各步地址。编辑页的快验 / AI 补全 / 「从正文
    //: 起跑」都要它——那些动作的材料挂在调试任务行上，而编辑页从来没有任务号。
    //: 由壳在打开时查一次（`/rules/last-debug`），调试跑完时由工作台写入。
    debug: { jobId: "", at: "", source: "", pages: [], steps: [] },
    //: 撤销/重做栈的响应式镜像（机制在 utils/transactionStack；这里只给界面读）
    history: { undoDepth: 0, redoDepth: 0, undoMeta: null, redoMeta: null },
    assistantChanged: [],
  });
  const history = createTransactionStack(5);

  function setChanged(meta) {
    const changes = meta && Array.isArray(meta.changes) ? meta.changes : [];
    state.assistantChanged = changes
      .map((c) => String((c && c.path) || "")).filter(Boolean);
  }

  function syncHistory() {
    state.history = {
      undoDepth: history.undoDepth,
      redoDepth: history.redoDepth,
      undoMeta: history.lastUndo ? clone(history.lastUndo.meta) : null,
      redoMeta: history.lastRedo ? clone(history.lastRedo.meta) : null,
    };
  }

  function resetHistory() {
    history.clear();
    state.assistantChanged = [];
    syncHistory();
  }

  const dirty = computed(() => state.draftRevision !== state.savedRevision);
  //: 跑整链的前提是「有一份源 + 有源 URL」：新建源在填 URL 之前没有任何可跑的目标。
  //: 有草稿时**只认草稿的地址**——另存态把地址腾空后，残留的入口 URL 不得让跑整链亮着
  const canDebug = computed(() => {
    const url = state.source
      ? String(state.source.bookSourceUrl || "")
      : String(state.sourceUrl || "");
    return !!url.trim();
  });

  function open(context = {}) {

    const source = clone(context.source || null);
    state.origin = context.origin || "list";
    state.source = source;
    state.baseSnapshot = clone(source);
    state.sourceUrl = String(context.sourceUrl || source?.bookSourceUrl || "");
    state.draftRevision += 1;
    state.savedRevision = context.draft ? state.draftRevision - 1 : state.draftRevision;
    state.userTags = [];
    state.statusLocked = false;
    state.saveAsMode = false;
    state.savedUrl = "";
    resetHistory();
    state.visible = true;
  }

  //: 壳加载到详情后的落位：成为新的**干净基线**。与 open 不同——不动修订计数、
  //: 不动模式与落点，所以编辑器切走再切回来不会丢草稿
  function replaceSource(source) {

    state.source = clone(source || null);
    state.baseSnapshot = clone(state.source);
    state.sourceUrl = String(state.source?.bookSourceUrl || state.sourceUrl || "");
    state.savedUrl = String(state.source?.bookSourceUrl || "");
    state.savedRevision = state.draftRevision;
    resetHistory();
  }

  function updateDraft(source) {

    const next = clone(source || null);
    if (JSON.stringify(next) === JSON.stringify(state.source)) return;
    state.source = next;
    state.sourceUrl = String(state.source?.bookSourceUrl || state.sourceUrl || "");
    state.draftRevision += 1;
  }

  function markSaved(source = state.source) {
    state.source = clone(source || null);
    state.baseSnapshot = clone(state.source);
    state.sourceUrl = String(state.source?.bookSourceUrl || state.sourceUrl || "");
    state.savedUrl = String(state.source?.bookSourceUrl || "");
    state.savedRevision = state.draftRevision;
    state.savedAt = Date.now();
    state.saveAsMode = false;
    resetHistory();
  }

  function setUserTags(tags) {
    state.userTags = [...new Set((tags || []).map((t) => String(t || "").trim()).filter(Boolean))];
  }

  //: 播种基线：把「当前草稿形态」定为干净（编辑器外部替换草稿后，把规范化过的
  //: 表单认作基线用）。**不携带保存语义**——不动 savedUrl / saveAsMode / savedAt，
  //: 那些只属于「落库」这一件事；用 markSaved 顶替的话，另存态刚把地址腾空就会被
  //: 编辑器的重新播种静默清掉（另存按钮消失、快速生成页签回来）。
  function settleDraft() {
    state.savedRevision = state.draftRevision;
  }

  function setStatusLocked(value) {
    state.statusLocked = !!value;
  }

  function setLoading(value) {
    state.loading = !!value;
  }

  //: 另存为：腾空草稿的源地址（另存必须换地址，Legado 以 URL 为主键）。
  //: savedUrl 留作取消还原与保存前 exists 探测的基准
  function startSaveAs() {
    if (!state.savedUrl || !state.source) return;
    state.saveAsMode = true;
    updateDraft({ ...clone(state.source), bookSourceUrl: "" });
  }

  function cancelSaveAs() {
    if (!state.saveAsMode) return;
    state.saveAsMode = false;
    if (state.source && state.savedUrl) {
      updateDraft({ ...clone(state.source), bookSourceUrl: state.savedUrl });
    }
  }

  /** 记下「最近一次调试」的材料。跑完调试由壳写，打开工作区由壳查。 */
  function setDebugMaterial({ jobId, at, source, pages, steps } = {}) {
    state.debug = {
      jobId: String(jobId || ""),
      at: String(at || ""),
      // source 标明这些材料的运行来源（本机引擎为 jvm）
      source: String(source || ""),
      pages: Array.isArray(pages) ? pages : [],
      steps: Array.isArray(steps) ? steps : [],
    };
  }

  /** 该步的页面材料（`page_id` 相同即同一页）。没有给 null，调用方据此提示。 */
  function pageOfStep(stepName) {
    const step = (state.debug.steps || []).find((s) => s && s.name === stepName);
    if (!step) return null;
    return (state.debug.pages || []).find((p) => p && p.page_id === step.page_id) || null;
  }

  //: 有没有材料可用（快验 / AI 补全的前提）。**不看新鲜度**：材料是当时抓的事实，
  //: 快验只是粗判；过旧要在界面上写明来源，不用闸门替用户做决定。
  const hasDebugMaterial = computed(() => !!state.debug.jobId);

  function discard() {
    state.source = clone(state.baseSnapshot);
    state.sourceUrl = String(state.source?.bookSourceUrl || state.sourceUrl || "");
    state.draftRevision += 1;
    state.savedRevision = state.draftRevision;
    state.saveAsMode = false;
    resetHistory();
  }

  /** 提交一次助手事务：快照当前草稿 → 写新草稿 → 压栈（上限 5）；返回是否有改动。 */
  function commit(source, meta = {}) {
    const before = clone(state.source || {});
    const after = clone(source || {});
    if (JSON.stringify(before) === JSON.stringify(after)) return false;
    updateDraft(after);
    history.commit(before, after, meta);
    setChanged(meta);
    syncHistory();
    return true;
  }

  /** 撤销最近一次事务：写回改前快照并返回恢复后的源；没有可撤销的返回 null。 */
  function undo() {
    const entry = history.undo();
    if (!entry) return null;
    const restored = clone(entry.value || {});
    updateDraft(restored);
    setChanged(history.lastUndo && history.lastUndo.meta);
    syncHistory();
    return clone(restored);
  }

  /** 重做最近一次撤销：写回改后快照并返回恢复后的源；没有可重做的返回 null。 */
  function redo() {
    const entry = history.redo();
    if (!entry) return null;
    const restored = clone(entry.value || {});
    updateDraft(restored);
    setChanged(history.lastUndo && history.lastUndo.meta);
    syncHistory();
    return clone(restored);
  }

  /** 用户手动改了某条规则：这条字段的「AI 修改」高亮消掉（撤销仍保留）。 */
  function ackField(path) {
    const target = String(path || "");
    if (!target || !state.assistantChanged.length) return;
    state.assistantChanged = state.assistantChanged.filter((p) => (
      p !== target && !p.startsWith(target + ".") && !target.startsWith(p + ".")
    ));
  }

  /**
   * 试关：干净就直接关并返回 true；有未保存改动返回 false，由调用方（壳组件）去问用户。
   *
   * **这里不弹框**：composable 不依赖任何 UI 库（它是纯 node 测试的对象）。
   * 也**不设「待确认」标记**——曾经设过 `closePending` 而没有消费者，结果是
   * 点关闭什么都没发生、也没有提示（用户以为关掉了）。
   */
  function requestClose() {
    if (dirty.value) return false;
    close();
    return true;
  }

  function close() {
    state.visible = false;
  }

  function clear() {
    close();
    state.source = null;
    state.baseSnapshot = null;
    state.sourceUrl = "";
    state.draftRevision = 0;
    state.savedRevision = 0;
    state.userTags = [];
    state.statusLocked = false;
    state.saveAsMode = false;
    state.savedUrl = "";
    state.loading = false;
    resetHistory();
  }

  return {
    state: readonly(state),
    dirty,
    canDebug,
    canUndo: computed(() => state.history.undoDepth > 0),
    canRedo: computed(() => state.history.redoDepth > 0),
    undoMeta: computed(() => state.history.undoMeta),
    redoMeta: computed(() => state.history.redoMeta),
    open,
    replaceSource,
    updateDraft,
    markSaved,
    setUserTags,
    settleDraft,
    setStatusLocked,
    setLoading,
    startSaveAs,
    cancelSaveAs,
    setDebugMaterial,
    pageOfStep,
    hasDebugMaterial,
    commit,
    undo,
    redo,
    ackField,
    discard,
    requestClose,
    close,
    clear,
  };
}
