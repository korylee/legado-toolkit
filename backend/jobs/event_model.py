# -*- coding: utf-8 -*-
"""事件账本的**唯一模型**：实体状态迁移（6 个核心字段 + data）。

事件不是「名字 + 任意字段」，而是「某个实体从/到某状态」：

    {entity, to, stage, field, reason_code, data, ts}

- `entity`: job / stage / material / candidate / ai_call / verify / engine / chunk / debug
- `to`: 状态（running/done/failed/skipped/...；由各实体的状态机约束）
- `stage` / `field`: 定位（job 级可空）
- `reason_code`: 只给码，文案在消费侧
- `data`: 结构化证据/参数

账本只写实体状态；生产端直接调用 `run_events.append_state`。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

#: 实体状态机（状态域在这里定义；`to` 必须落在对应实体的状态里）。
ENTITY_STATES: Dict[str, frozenset] = {
    "job": frozenset({"running", "resumed", "done", "failed", "cancelled", "skipped"}),
    "repair": frozenset({"diagnosed", "candidate", "needs_evidence", "done", "failed"}),
    "stage": frozenset({"running", "done", "failed", "skipped", "debugging",
                        "debugged", "debug_retry", "confirmed", "fallback_failed"}),
    "material": frozenset({"blocked", "rendered", "unsettled", "skipped",
                           "webview_applied", "webview_rejected", "webview_skipped",
                           "header_applied"}),
    "candidate": frozenset({"tried", "strong", "weak", "accepted", "fallback",
                            "provisional", "blocked", "skipped", "derived"}),
    "ai_call": frozenset({"running", "done", "failed"}),
    "verify": frozenset({"passed", "failed", "pending"}),
    "engine": frozenset({"preparing", "prepared", "waiting", "stage"}),
    "chunk": frozenset({"running", "done", "failed", "stalled"}),
    "debug": frozenset({"running", "line", "done", "failed"}),
    "login_check": frozenset({"running", "done", "failed"}),
    #: 阶段助手对外进度（`data.code` 给阶段码，文案在消费侧）
    "assistant": frozenset({"running", "done", "failed"}),
}


def reduce_states(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 `(entity, stage, field)` 归约出最新状态列表（供新 reducer/测试用）。"""
    states: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for rec in records or []:
        if not isinstance(rec, dict) or "entity" not in rec:
            continue
        key = (str(rec.get("entity")), str(rec.get("stage") or ""),
               str(rec.get("field") or ""))
        states[key] = {"entity": key[0], "stage": key[1], "field": key[2],
                       "state": str(rec.get("to") or ""),
                       "reason_code": str(rec.get("reason_code") or ""),
                       "data": rec.get("data") or {}, "ts": rec.get("ts")}
    return list(states.values())
