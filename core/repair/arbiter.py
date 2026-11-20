# -*- coding: utf-8 -*-
"""语义裁决口：候选都已被**引擎验过「能取到」**，这里只让 agent 选哪一条是正文。

三条边界：

- **只返回序号，不写规则**——最坏是选错块，不会产出跑不通的规则；
- **证据来自引擎实际取到的东西**（样例图片 URL、条数、class/id、邻近文本），
  不是压缩大纲——这正是「礼物块 8 张图标 vs 真章节 6 张页面图」能被分开的原因；
- 失败/超时/拿不准一律 ``None``，调用方按结构排序回退，并在事件里标注
  「回退，不是判定」（AGENTS #4：不能把回退说成结论）。
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Optional

_SYSTEM = ("你是漫画书源生成链的裁决器。只看候选证据，判断哪一块是这一章的正文。"
           "只输出 JSON，不要解释。")
_PROMPT = """下面每个候选块都已通过引擎验证「能取到图片」。请判断哪一块是**这一章的正文**。

【判断依据】
- 正文是连续编号的页面图，图片 URL 通常在同一目录；
- logo、头像、礼物/打赏、推荐位、评论、广告、二维码都不是正文；
- 若候选的图来自多个互不相关的位置（例如同时含礼物图标和页面图），它不是正文。

【候选】
%s

只输出 JSON：{"index": 1, "reason": "一句话理由"}；判断不了就 {"index": 0}。
"""

_LIST_SYSTEM = ("你是书源生成链的裁决器。只看候选证据，判断哪一组条目是对的列表。"
                "只输出 JSON，不要解释。")
_LIST_PROMPT = """下面每组条目都已通过引擎验证「能取到」。目标：%s

【判断依据】
- %s
- 条目名应与搜索词相关；链接应属于同一本书/同一目录；
- 导航、帮助、页脚、推荐位、日更榜都不是目标列表。

【候选】
%s

只输出 JSON：{"index": 1, "reason": "一句话理由"}；判断不了就 {"index": 0}。
"""

_LIST_ROLE = {
    "search": ("找出**搜索结果里的书**（不是导航/页脚链接）",
               "书名应包含搜索词，链接应是书籍详情页"),
    "toc": ("找出**这本书的目录**（不是推荐位/日更榜）",
            "章节名应是章节标题，章节链接应属于这本书（含书页路径里的 id/slug）"),
}


def _option_lines(options: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for i, opt in enumerate(options, 1):
        facts = opt.get("facts") or {}
        urls = "、".join(str(u) for u in (facts.get("sample_urls") or [])[:3])
        lines.append(
            "%d. 容器=%s；图 %s 张；样例 URL：%s；class/id：%s；邻近文本：%s"
            % (i, str(opt.get("selector") or "")[:60], facts.get("images"),
               urls or "（无）",
               ",".join(str(c) for c in (facts.get("classes") or [])[:4]) or "（无）",
               str(facts.get("near_text") or "")[:40] or "（无）"))
    return "\n".join(lines)


def _parse_index(text: str, n: int) -> Optional[int]:
    m = re.search(r"\{[^{}]*\}", str(text or ""))
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    try:
        idx = int(data.get("index") or 0)
    except Exception:
        return None
    return idx if 1 <= idx <= n else None


async def pick_content(options: List[Dict[str, Any]],
                       timeout: float = 30.0) -> Optional[int]:
    """返回 **0 基**下标；``None`` = 不裁决（调用方回退）。"""
    if len(options) < 2:
        return 0 if options else None
    from core.repair.llm import LLMClient

    try:
        text = await asyncio.wait_for(
            LLMClient().chat(_SYSTEM, _PROMPT % _option_lines(options), temperature=0),
            timeout=timeout)
    except Exception:
        return None
    idx = _parse_index(text, len(options))
    return (idx - 1) if idx else None


def _entry_lines(options: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for i, opt in enumerate(options, 1):
        samples = opt.get("samples") or []
        shown = "；".join("%s → %s" % (str(s.get("name") or "")[:16],
                                       str(s.get("url") or "")[:48])
                         for s in samples[:3] if isinstance(s, dict))
        lines.append(
            "%d. 容器=%s；条数=%s；样例：%s；关键词命中=%s；同书=%s；站外=%s"
            % (i, str(opt.get("selector") or "")[:60], opt.get("items"),
               shown or "（无）",
               "%d%%" % round(100 * float(opt.get("keyword_hits") or 0)),
               "%d%%" % round(100 * float(opt.get("same_book") or 0)),
               "%d%%" % round(100 * float(opt.get("off_site") or 0))))
    return "\n".join(lines)


async def pick_entries(stage: str, options: List[Dict[str, Any]],
                       context: Optional[Dict[str, Any]] = None,
                       timeout: float = 30.0) -> Optional[int]:
    """列表段（search/toc）裁决：返回 **0 基**下标；``None`` = 不裁决。

    关键词命中、章节是否含书页 id 这些**不再当硬判据**，只作为证据交 here 判断
    （它们是词法/弱结构信号，模糊搜索或 API 型章节地址都可能不满足）。
    """
    if len(options) < 2:
        return 0 if options else None
    role, hint = _LIST_ROLE.get(stage, ("找出正确的列表", "综合判断"))
    kw = str((context or {}).get("keyword") or "").strip()
    if kw:
        hint = "%s；本次搜索词是「%s」" % (hint, kw)
    from core.repair.llm import LLMClient

    prompt = _LIST_PROMPT % (role, hint, _entry_lines(options))
    try:
        text = await asyncio.wait_for(
            LLMClient().chat(_LIST_SYSTEM, prompt, temperature=0), timeout=timeout)
    except Exception:
        return None
    idx = _parse_index(text, len(options))
    return (idx - 1) if idx else None