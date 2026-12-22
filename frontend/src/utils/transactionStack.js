// 通用事务历史栈：只保存「改前 / 改后」快照与不透明元数据，不认识书源、表单或 Vue。
// 机制与业务分开后，调用方只负责把快照交进来，撤销/重做/上限/清空都在这里。

export function createTransactionStack(limit = 5) {
  const max = Number.isFinite(limit) && limit > 0 ? Math.floor(limit) : 5;
  const undoStack = [];
  const redoStack = [];

  function pushBounded(stack, entry) {
    stack.push(entry);
    if (stack.length > max) stack.shift();
  }

  /** 记一次事务：`before` / `after` 是调用方给的不透明快照；新事务清空 redo。 */
  function commit(before, after, meta = {}) {
    pushBounded(undoStack, { before, after, meta });
    redoStack.length = 0;
    return undoStack.length;
  }

  /** 撤销最近一次事务，返回改前快照；没有可撤销的返回 null。 */
  function undo() {
    const entry = undoStack.pop();
    if (!entry) return null;
    pushBounded(redoStack, entry);
    return { value: entry.before, meta: entry.meta };
  }

  /** 重做最近一次被撤销的事务，返回改后快照；没有可重做的返回 null。 */
  function redo() {
    const entry = redoStack.pop();
    if (!entry) return null;
    pushBounded(undoStack, entry);
    return { value: entry.after, meta: entry.meta };
  }

  function clear() {
    undoStack.length = 0;
    redoStack.length = 0;
  }

  return {
    commit,
    undo,
    redo,
    clear,
    get canUndo() { return undoStack.length > 0; },
    get canRedo() { return redoStack.length > 0; },
    get undoDepth() { return undoStack.length; },
    get redoDepth() { return redoStack.length; },
    get lastUndo() { return undoStack[undoStack.length - 1] || null; },
    get lastRedo() { return redoStack[redoStack.length - 1] || null; },
    get limit() { return max; },
  };
}
