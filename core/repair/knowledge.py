# -*- coding: utf-8 -*-
"""生成知识的**可编辑事实源**：从 `knowledge/lessons.json` 读「某形态 → 某做法」的经验。

提示词里有一类知识**天生要不断更新**（某 CMS 的章节容器长什么样、某站正文怎么取），
原先只能改 `suggest.py` 的常量，等于每加一条就要发版。放进版本库的 JSON 后：
**改知识 = 改文件**，可 review、可 diff、可回滚（同 AGENTS #10：知识只有一处权威）。

用 JSON 而不是 YAML：条目已是扁平字段，两者等价；JSON 没有注释语法，理由与观察依据
落在条目的 `why` 字段里。

**这里只读、只筛，不判对错**：一条经验对不对由写它的人负责（见 `why`），
本模块不替它做验收（AGENTS #3：验收只认引擎）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from core.paths import ROOT

#: 知识文件位置（进版本库）。改路径要同时改 `scripts/distill_lessons.py` 的输出位置。
KNOWLEDGE_DIR = ROOT / "knowledge"
LESSONS_PATH = KNOWLEDGE_DIR / "lessons.json"
PROPOSED_DIR = KNOWLEDGE_DIR / "proposed"

#: `scope` 允许值。shape=按页面结构(markers)命中；cms=按 CMS 结构命中(同 shape 机制，
#: 语义上标明这套选择器属于某个 CMS)；site=只在来源站(bookSourceUrl 的 host)匹配时注入。
SCOPES = ("shape", "cms", "site")


@dataclass
class LessonSet:
    """一次加载的结果：可用条目 + 被跳过的坏条目原因（AGENTS #4：坏数据要说出来）。"""

    lessons: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _host(url: str) -> str:
    try:
        return (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def _valid(entry: Any, idx: int, warnings: List[str]) -> Optional[Dict[str, Any]]:
    """逐条校验：缺 id/steps/tip 的跳过并记原因；其余补默认值。"""
    if not isinstance(entry, dict):
        warnings.append("第 %d 条不是对象，已跳过" % (idx + 1))
        return None
    eid = str(entry.get("id") or "").strip()
    steps = entry.get("steps")
    tip = str(entry.get("tip") or "").strip()
    if not eid:
        warnings.append("第 %d 条缺 id，已跳过" % (idx + 1))
        return None
    if not isinstance(steps, list) or not steps:
        warnings.append("%s 的 steps 不是非空数组，已跳过" % eid)
        return None
    if not tip:
        warnings.append("%s 缺 tip，已跳过" % eid)
        return None
    scope = str(entry.get("scope") or "shape").strip().lower()
    if scope not in SCOPES:
        warnings.append("%s 的 scope=%r 不认识，按 shape 处理" % (eid, scope))
        scope = "shape"
    markers = [str(m) for m in (entry.get("markers") or []) if str(m).strip()]
    return {
        "id": eid,
        "steps": [str(s) for s in steps],
        "markers": markers,
        "scope": scope,
        "host": str(entry.get("host") or "").strip().lower(),
        "tip": tip,
        #: 没有它会在哪一步做错（随条目存、随条目改）。
        "why": str(entry.get("why") or "").strip(),
        "status": str(entry.get("status") or "active").strip().lower(),
        #: 退役理由（仅 status=retired 时有意义）。
        "retired_reason": str(entry.get("retired_reason") or "").strip(),
    }


def load_lessons(path=None) -> LessonSet:
    """读知识文件。文件不存在 = 空集（正常，尚未建库）；解析失败 = 空集 + 一条警告。"""
    p = path or LESSONS_PATH
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        return LessonSet()
    try:
        data = json.loads(raw or "{}")
    except ValueError as exc:
        return LessonSet(warnings=["知识文件解析失败，本次不注入任何经验：%s" % str(exc)[:200]])
    items = data.get("lessons") if isinstance(data, dict) else None
    out = LessonSet()
    for i, entry in enumerate(items or []):
        v = _valid(entry, i, out.warnings)
        if v is not None:
            out.lessons.append(v)
    return out


def match_lessons(ctx: Dict[str, Any], lessons: Optional[List[Dict[str, Any]]] = None,
                  ) -> List[Dict[str, Any]]:
    """挑出**本页适用**的经验：status=active、step 命中、且 scope 前提成立。

    前提判据（与 `_sec_known_encoding` 同源）：
      - site：`book_source_url` 的 host 必须等于 entry.host；
      - cms/shape：给了 markers 就要页面文本里出现其一；没给 markers 视为「无条件适用」。
    返回按 id 排序（prompt_hash 稳定）。
    """
    if lessons is None:
        lessons = load_lessons().lessons
    step = str(ctx.get("step") or "")
    html = str(ctx.get("html") or "")
    src_host = _host(str(ctx.get("book_source_url") or ""))
    hits: List[Dict[str, Any]] = []
    for e in lessons:
        if e.get("status") != "active":
            continue
        if step not in (e.get("steps") or []):
            continue
        if e.get("scope") == "site":
            if not src_host or not e.get("host") or src_host != e["host"]:
                continue
        else:
            markers = e.get("markers") or []
            if markers and not any(m in html for m in markers):
                continue
        hits.append(e)
    return sorted(hits, key=lambda x: x["id"])
