# -*- coding: utf-8 -*-
"""DOM 选择器小工具：**唯一选择器**只在这里造一份。

候选规则只允许**稳定特征**（tag + class）：id 是「这一页的偶然」不是「这个站的规则」
（实测小爱漫画长书页有 `#chapter-grid`、短书页没有，绑 id 的规则换书就取 0 条）。
所以列表候选走 :func:`stable_selector_for`；同一形状出现多个容器时由 `list_candidates`
改用「按数据取最完整容器」的候选，而不是给某个容器造 id 选择器。

可用 class 的判据复用 ``core.candidates._classes_of``（剔黑名单、工具类排后）。
"""
from __future__ import annotations

import re

from core.candidates import _classes_of


def selector_for(el, soup, max_classes: int = 2) -> str:
    """元素 → 唯一选择器（id 优先）；造不出唯一的返回空串。

    **列表候选不要用它**：它优先 id，而 id 常只在部分页面上有。取值类候选（如正文容器）
    仍可用——那里 id 是站点自己给内容块的固定标记。
    """
    tag = str(el.name or "").lower()
    if not tag:
        return ""
    el_id = str(el.get("id") or "")
    cands = []
    if el_id and re.match(r"^[\w-]+$", el_id):
        cands.append("%s#%s" % (tag, el_id))
    classes = _classes_of(el, max_classes)
    if classes:
        cands.append(tag + "".join("." + c for c in classes))
    for sel in cands:
        try:
            if len(soup.select(sel)) == 1:
                return sel
        except Exception:
            continue
    return ""


def stable_selector_for(el, soup, max_classes: int = 2) -> str:
    """只用 **class 结构**的唯一选择器；class 不唯一就返回空串。

    不唯一 = 同一形状有多个容器，交给 `list_candidates` 的「多容器」分支处理
    （按本书链接计数取最完整的那一个），比绑一个只在部分页面存在的 id 更可靠。
    """
    tag = str(el.name or "").lower()
    if not tag:
        return ""
    classes = _classes_of(el, max_classes)
    if classes:
        sel = tag + "".join("." + c for c in classes)
        try:
            if len(soup.select(sel)) == 1:
                return sel
        except Exception:
            pass
    el_id = str(el.get("id") or "")
    if el_id and re.match(r"^[\w-]+$", el_id):
        sel = "%s#%s" % (tag, el_id)
        try:
            if len(soup.select(sel)) == 1:
                return sel
        except Exception:
            pass
    return ""


def shape_selector(el) -> str:
    """元素的**形状**选择器（tag + class），**不要求唯一**——用于把同形状的容器成组取。"""
    tag = str(el.name or "").lower()
    classes = _classes_of(el, 2)
    if not tag or not classes:
        return ""
    return tag + "".join("." + c for c in classes)
