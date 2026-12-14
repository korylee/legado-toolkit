# -*- coding: utf-8 -*-
"""从正文（规则产物）抽图片地址的唯一实现。

图片地址可能带 Legado 的 URL 选项 url,{json}（如 ,{"headers":{"Referer":...}}），
选项 JSON 自带未转义的引号。普通 src="([^"]+)" 会在第一个引号处截断，把「已写好的
选项」当成缺失。这里从 ``,{`` 起做字符串感知的括号配对找选项结尾——标签内最后一对
引号的启发式会把 src 之后的属性（``alt="x"``）一起卷进地址。
"""
from __future__ import annotations

import re
from typing import List

_IMG_TAG = re.compile(r"<img\b[^>]*>", re.I | re.S)
_SRC = re.compile(r"""\bsrc\s*=\s*(["'])(.*?)\1""", re.I | re.S)
_BARE_URL = re.compile(r"""https?://[^\s"'<>]+""", re.I)


def _options_end(text: str, brace: int) -> int:
    """``text[brace]`` 是 ``{``；返回配对 ``}`` 之后的下标，未配对返回 -1。

    只数字符串外的括号：选项里的 Referer 等值本身可能带引号、转义和花括号。
    """
    depth = 0
    quote = ""
    escaped = False
    for i in range(brace, len(text)):
        ch = text[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return -1


def _src_value(tag: str) -> str:
    m = _SRC.search(tag)
    if not m:
        return ""
    raw = m.group(2)
    # 只在 src 自己的值里找选项起点：标签里后面的属性也可能带 `,{`
    marker = raw.find(",{")
    if marker < 0:
        return raw.strip()
    end = _options_end(tag, m.start(2) + marker + 1)
    if end < 0:
        # 选项没闭合：只能按属性正则的截断值取（至少还是个 URL 前缀），
        # 不把 src 之后的属性卷进来。
        return raw.strip()
    return tag[m.start(2):end].strip()


def _bare_urls(text: str) -> List[str]:
    """裸地址形态：命中 ``,{`` 时用同一份括号配对取全，并跳过选项里嵌的 URL。"""
    out: List[str] = []
    consumed = -1
    for m in _BARE_URL.finditer(text):
        if m.start() < consumed:
            continue
        raw = m.group(0)
        marker = raw.find(",{")
        if marker >= 0:
            end = _options_end(text, m.start() + marker + 1)
            if end > 0:
                raw = text[m.start():end]
                consumed = end
        out.append(raw)
    return out


def content_image_urls(html: str) -> List[str]:
    """正文 → 图片地址列表（保留 ,{...} 选项）；没有 <img> 时退回裸地址。"""
    text = str(html or "")
    out: List[str] = []
    for tag in _IMG_TAG.findall(text):
        value = _src_value(tag)
        if value:
            out.append(value)
    if out:
        return out
    return _bare_urls(text)
