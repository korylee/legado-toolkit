# -*- coding: utf-8 -*-
"""书源草稿的前后改动集：给「查看改动 / 撤销 / 字段高亮」的唯一形状。

结果是按点分路径列出的 ``{path, before, after, kind}``（kind = add / remove / update）。
只比较字典与标量；数组整体变化按列表值记在对应路径上（源配置里的规则组都是对象，
数组只会出现在非规则字段上）。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List


def _path(parent: str, key: str) -> str:
    return "%s.%s" % (parent, key) if parent else str(key)


def _walk(before: Any, after: Any, path: str, out: List[Dict[str, Any]]) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after)):
            child = _path(path, str(key))
            if key not in before:
                out.append({"path": child, "before": None,
                            "after": copy.deepcopy(after[key]), "kind": "add"})
            elif key not in after:
                out.append({"path": child, "before": copy.deepcopy(before[key]),
                            "after": None, "kind": "remove"})
            else:
                _walk(before[key], after[key], child, out)
        return
    if before != after:
        out.append({"path": path, "before": copy.deepcopy(before),
                    "after": copy.deepcopy(after), "kind": "update"})


def diff_source_changes(before: Any, after: Any) -> List[Dict[str, Any]]:
    """两个源对象的改动集（顺序稳定）。"""
    out: List[Dict[str, Any]] = []
    _walk(before if isinstance(before, dict) else {},
          after if isinstance(after, dict) else {}, "", out)
    return out
