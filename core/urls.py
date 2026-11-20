# -*- coding: utf-8 -*-
"""URL 工具。从 add_source 抽出，避免 core 反向依赖 services。"""

import json
import re
from typing import Any, Dict, Tuple
from urllib.parse import urljoin, urlparse

#: Legado 的 URL 选项分隔：``url,{json}``。逗号两侧允许空白（实测源里见过）。
#: 与 ``AnalyzeUrl.paramPattern`` 同语义（钉在 tests/test_checker_judge.py 的 UrlOptionTests）。
_URL_OPTION_RE = re.compile(r"\s*,\s*(?=\{)")


def split_url_options(rule: str) -> Tuple[str, Dict[str, Any]]:
    """把 ``url,{json}`` 拆成 ``(url, 选项 dict)``。

    **JSON 解不出来时照样把 URL 切下来**、选项当空——这是**对齐 App**，不是随手：
    Legado 先按 `paramPattern` 切出 `urlNoOption` 拿去发请求，**之后**才解析选项；
    解析失败只是不应用选项，URL 已经被切了（`AnalyzeUrl.kt:219-231`）。

    从 checker 抽来：它是对 URL 语法的解析，不是校验逻辑，而补抓
    （core/app_debug.py）也要用它且不该为此拉进 checker 的依赖链。
    """
    text = rule or ""
    m = _URL_OPTION_RE.search(text)
    if not m:
        return text, {}
    url = text[:m.start()]
    try:
        opt = json.loads(text[m.end():])
    except Exception:
        return url, {}
    return url, opt if isinstance(opt, dict) else {}


def split_url_options_raw(text: str) -> Tuple[str, "str | None"]:
    """``(裸地址, 选项原文或 None)``——把「有没有选项」与「选项是什么」分开问。

    为什么不能只用 `split_url_options`：那个函数在**没有选项**和**选项解不出来**两种
    情况下都返回 `{}`，而这两种对「改写一条 URL 规则」是相反的结论——前者可以直接接
    一段新选项，后者（已经有一段解不出来的）再接下去，上游只取**第一个** `,{` 之后的
    内容（`AnalyzeUrl.paramPattern`），我们加的会被静默丢掉。
    """
    text = str(text or "")
    m = _URL_OPTION_RE.search(text)
    return (text, None) if not m else (text[:m.start()], text[m.end():])


def has_option(text: str, name: str) -> bool:
    """这条地址的选项里**解析得出** `name` 吗（不看子串）。

    `"webView" in url` 对双选项、`##` 被吞、选项落在 URL 中间三种失效全判通过
    （`backend/jobs/debug_materials._has_webview_option` 的注释里记着实测）。
    解析不出选项时返回 False——那属于 :func:`ensure_option` 的 ``bad``，不能当「有」。
    """
    _bare, opts = split_url_options(str(text or ""))
    return bool(opts.get(name))


def ensure_option(text: str, name: str, value: Any = True) -> Tuple[str, str, str]:
    """给一条地址保证带 `name: value` → ``(改后, state, reason)``。reason 非空 = 没改。

    state：``already``（已有同值）/ ``appended``（原来没有选项，尾部接一段）/
    ``merged``（已有一段可解析的选项，并进去）/ ``bad``（选项解不出，不能瞎接）。

    为什么不能只查子串再拼：上游只取**第一个** `,{` 之后的内容，拼成两段会让前一段被
    静默吃掉；而「解不出」与「没有选项」是相反的处理（前者不许动，后者可以接）——
    这正是 :func:`split_url_options_raw` 存在的理由。
    """
    raw = str(text or "")
    if not raw.strip():
        return "", "", "地址为空"
    bare, tail = split_url_options_raw(raw)
    if tail is None:
        payload = json.dumps({name: value}, ensure_ascii=False, separators=(",", ":"))
        return raw + "," + payload, "appended", ""
    try:
        opts = json.loads(tail)
    except ValueError:
        return "", "", "已经带了一段选项，但它不是能解析的 JSON"
    if not isinstance(opts, dict):
        return "", "", "带的那段选项不是对象"
    if opts.get(name) == value or (value is True and opts.get(name)):
        return raw, "already", ""
    merged = dict(opts)
    merged[name] = value
    payload = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
    return bare + "," + payload, "merged", ""


def abs_url(base_url: str, href: str) -> str:
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith(("http://", "https://")):
        return href
    return urljoin(base_url or "", href)


def toc_url_looks_like_chapter(toc_value: str, book_url: str) -> bool:
    """目录页规则取到的是不是「本书某章节」的地址。

    详情页本身是目录页时，`ruleBookInfo.tocUrl` 应留空；AI 常把第一条章节链接
    （如 ``/97068-E9Q82/1.html``）当目录页。这里只回答形状，不猜站点：
    同一本书路径下、最后一段像章节文件（``1.html`` / ``12.php``）就当章节链接。
    """
    toc, _ = split_url_options(str(toc_value or ""))
    book, _ = split_url_options(str(book_url or ""))
    if not toc.strip() or not book.strip():
        return False
    toc_abs = abs_url(book_url, toc)
    book_abs = abs_url(book_url, book)
    toc_path = urlparse(toc_abs).path.rstrip("/")
    book_path = urlparse(book_abs).path.rstrip("/")
    if not book_path or not toc_path.startswith(book_path + "/"):
        return False
    tail = toc_path[len(book_path) + 1:]
    return bool(re.match(r"^\d+\.(?:html?|php|shtml)$", tail, re.I))


def rule_url(base_url: str, raw_value: str) -> str:
    """把**规则产出的 URL**变成可直接请求的地址：先剥 `,{json}` 选项，再补绝对地址。

    两件事必须一起做。选项里装的是 **App 才懂的东西**（`webView` / `method` /
    `body`），带上它去发请求必然拿不到页面——实测
    `.../1.html,{"webView":true}` 返回 **404**，同一个地址剥掉选项后返回 **200**。
    后果不是「少验一点」：`_probe_content` 会把 404 写成
    `正文请求失败(status=404)`，读起来像**源坏了**，而其实是我们拼错了地址
    ——AGENTS #4 的同一类错：不能把我们的问题说成源的问题。

    与 `core/app_debug.py` 里那条**保留选项尾巴**的用法不同：那边要把 URL 连同
    选项一起当身份存起来（`absolute + tail`），这里只要一个能发的地址。
    """
    pure, _opts = split_url_options(str(raw_value or ""))
    return abs_url(base_url, pure)
