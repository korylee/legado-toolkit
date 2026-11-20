# -*- coding: utf-8 -*-
"""列表 / 容器类目标的**确定性候选**：重复条目 + 同前缀链接 → 规则，交引擎验收。

为什么不走 DOM 大纲：大纲是有损摘要（深度、折叠、预算），曾把列表压没、把不同
结构的块折成一块；而列表目标的判据本来就简单——**同一层反复出现、每个条目里
有一个链接、链接共享同一前缀**。直接从完整 DOM 数这些，信息不会丢。

候选只负责「像不像」，**能不能用由引擎裁决**（`_fill_stage` 里逐个试）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from core.repair.dom import selector_for

#: 条目数门限。toc 要 3 个：两个链接常是「上一页/下一页」；搜索页 2 个也可能成立。
MIN_ITEMS = {"toc": 3, "search": 2}
#: 同前缀链接至少要这么长、且带路径斜杠——太短的公共前缀（如 `http://`）没有意义。
#: 6 是 `/comic/` 的长度下限：不同书的搜索卡片常只共享到这一层。
MIN_PREFIX = 6
#: 每个容器最多产几条候选（去重后按条目数排序取前几个）。
MAX_CANDIDATES = 6
#: 只在这些标签下找容器：`a`/`span` 这类太碎，`html`/`body` 会把整页当一个列表。
CONTAINER_TAGS = ("div", "ul", "ol", "section", "article", "main", "table", "dl")


def _shape(el) -> tuple:
    """条目形状：标签 + 类名（**去掉数字**）。

    类名里的序号会拆散同构分组：实测 2026-11-08 benzhu 的章节条目是
    `li.j-chapter-item chapter__item chapter-1454076`，每条尾巴都不同，
    240 条被拆成 240 个「单条组」，候选直接漏掉。去掉数字后它们同形。
    """
    classes = tuple(re.sub(r"\d+", "", str(c)) for c in (el.get("class") or []))
    return (str(el.name or ""), classes)


def _first_link(el) -> Optional[Any]:
    for a in el.find_all("a"):
        href = str(a.get("href") or "").strip()
        if href and not href.lower().startswith(("javascript:", "#", "mailto:")):
            return a
    return None


def _common_prefix(urls: List[str]) -> str:
    urls = [u for u in urls if u]
    if len(urls) == 1:
        # 单结果：没有「同前缀」可验，退回它所在目录（`/comic/`）；是否真是结果
        # 由「条目文本含关键词」在候选侧先筛、引擎和关键词判据再验。
        u = urls[0]
        return u[:u.rfind("/") + 1] if "/" in u else ""
    if len(urls) < 2:
        return ""
    prefix = urls[0]
    for u in urls[1:]:
        i = 0
        limit = min(len(prefix), len(u))
        while i < limit and prefix[i] == u[i]:
            i += 1
        prefix = prefix[:i]
    if len(prefix) < MIN_PREFIX or "/" not in prefix:
        return ""
    return prefix


def _norm(text: Any) -> str:
    return "".join(str(text or "").split()).casefold()


def _text_has(el, keyword: str) -> bool:
    want = _norm(keyword)
    return bool(want) and want in _norm(el.get_text(" ", strip=True))


def _link_prefix(items: List[Any]) -> str:
    """一组条目里链接的公共前缀；条目缺链接或前缀太短 → 空串（不成候选）。"""
    hrefs = []
    for item in items:
        a = _first_link(item)
        if a is None:
            return ""
        hrefs.append(urlsplit(str(a.get("href") or "")).path or str(a.get("href")))
    return _common_prefix(hrefs)


def _rules_for(stage: str, container_sel: str, item_tag: str) -> Dict[str, str]:
    item = "%s > %s" % (container_sel, item_tag)
    if stage == "toc":
        return {"chapter_list": item, "chapter_name": "a@text", "chapter_url": "a@href"}
    return {"book_list": item, "book_url": "a@href", "name": "a@text"}


def list_candidates(stage: str, html: str, keyword: str = "") -> List[Dict[str, Any]]:
    """按条目数排序的候选：``[{"rules", "items", "prefix", "why"}]``。

    只做「像不像」的初筛（重复条目 + 链接同前缀 + 选择器唯一），**不判可用**——
    调用方逐个交引擎，通过即用。

    ``keyword`` 只在 search 段用：允许**单结果**（搜索页常只出一条），但条目文本必须
    含搜索词——单条没有「同前缀」可验，没有这条门槛等于把每个单链容器都当候选。
    """
    if stage not in MIN_ITEMS:
        return []
    try:
        soup = BeautifulSoup(html or "", "html.parser")
    except Exception:
        return []
    single_ok = stage == "search" and bool(str(keyword or "").strip())
    min_items = 1 if single_ok else MIN_ITEMS[stage]
    out: List[Dict[str, Any]] = []
    seen = set()
    for el in soup.find_all(CONTAINER_TAGS):
        kids = [k for k in el.find_all(recursive=False) if getattr(k, "name", None)]
        if len(kids) < min_items:
            continue
        # 连续的同形状兄弟：列表条目通常就这一组
        groups: List[tuple] = []
        for kid in kids:
            key = _shape(kid)
            if groups and groups[-1][0] == key:
                groups[-1][1].append(kid)
            else:
                groups.append((key, [kid]))
        for (tag, _cls), items in groups:
            if len(items) < min_items:
                continue
            if len(items) == 1 and single_ok and not _text_has(items[0], keyword):
                continue
            prefix = _link_prefix(items)
            if not prefix:
                continue
            sel = selector_for(el, soup)
            if not sel:
                continue
            key = (sel, tag)
            if key in seen:
                continue
            seen.add(key)
            rules = _rules_for(stage, sel, tag)
            out.append({"rules": rules, "items": len(items), "prefix": prefix,
                        "why": "重复条目 %d 个、链接同前缀 %s" % (len(items), prefix[:60])})
    out.sort(key=lambda c: (-c["items"], -len(c["prefix"])))
    return out[:MAX_CANDIDATES]