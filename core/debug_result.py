# -*- coding: utf-8 -*-
"""调试结果体的**读法**：从 ``{steps, pages}`` 里按名字找一步、按步找它那一页。

为什么要有它：同一段 `next((s for s in result["steps"] if s.get("name") == …))`
在任务体、材料层与判据里写了十几遍，一处把页键写成 ``page_id`` 就会对不上，而且**不报错**
——只是找不到，调用方看到的是「这一页没有材料」（AGENTS #12：读不到别当事实）。

两条键约定（来自引擎结果体，两处必须一起改）：
  - ``steps[].name``  步骤名（``search`` / ``bookUrl`` / ``toc`` / ``content``）；
  - ``steps[].page_id`` → ``pages[].id``  这一步取到的是哪一页。

这里只**读**，不判错：缺任务、缺这一步的 HTTP 语义由调用方（``debug_materials``）决定，
任务体那边缺了就是缺了（各自给 ``{}`` / ``None`` 即可）。
"""
from __future__ import annotations

from typing import Any, Dict, Optional


def step_of(result: Any, name: str, default: Any = None) -> Any:
    """``steps[]`` 里第一条 ``name == name`` 的步骤；没有给 ``default``。"""
    steps = result.get("steps") if isinstance(result, dict) else None
    hit = next((s for s in (steps or [])
                if isinstance(s, dict) and s.get("name") == name), None)
    return default if hit is None else hit


def page_map(result: Any) -> Dict[str, Dict[str, Any]]:
    """``{page_id: page}``——按 ``pages[].id`` 建索引（键一律转字符串）。"""
    pages = result.get("pages") if isinstance(result, dict) else None
    return {str(p.get("id") or ""): p for p in (pages or []) if isinstance(p, dict)}


def page_of(result: Any, step: Optional[Dict[str, Any]], default: Any = None) -> Any:
    """这一步取到的那一页（``step["page_id"]`` → ``pages[].id``）；没有给 ``default``。"""
    if not isinstance(step, dict):
        return default
    hit = page_map(result).get(str(step.get("page_id") or ""))
    return default if hit is None else hit