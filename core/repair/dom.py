# -*- coding: utf-8 -*-
"""DOM 选择器小工具：**唯一选择器**只在这里造一份。

id 优先，否则 tag + 前两个**可用** class（可用性判据复用
``core.candidates._classes_of``：剔黑名单、工具类排后）。选择器必须唯一——
不唯一会扩到别的块，引擎那关验不过，但候选在本地看起来「像」。
"""
from __future__ import annotations

import re

from core.candidates import _classes_of


def selector_for(el, soup, max_classes: int = 2) -> str:
    """元素 → 唯一选择器；造不出唯一的（无 id 且 class 不唯一）返回空串。"""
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