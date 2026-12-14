# -*- coding: utf-8 -*-
"""连 App 调试：借「阅读」App 内建的调试 WebSocket 跑一次完整链路。

为什么需要它
------------
本项目是给「阅读」App 产源的**离线**工具，但实测 56.5% 的源含 JS 规则
（``<js>`` / ``@js:``），静态解析拿不到值——那不是源坏了，是同一段规则必须由
App 自己的引擎执行。而 App 内建了一个**给 PC 用的调试 WebSocket**：Rhino JS、cookie、
webView、正文分页全都在。我们只当客户端——**App 一行源码都不用改**。

协议（已实测）
---------------------------------------------------
- 连接 ``ws://<手机IP>:1123/bookSourceDebug``（**WS 端口 = App 的 HTTP 端口 + 1**）
- 请求 ``{"tag": <书源导入原文>, "key": <调试目标>}``
- **``tag`` 必须用 ``raw_json.bookSourceUrl``（导入原文）**：我们库里的
  ``source_url`` 是规范化过的（``strip().rstrip("/").lower()``，见
  core/loader.py），实测与原文有 20.7% 不一致（主要是尾部斜杠）。用错时 App 的
  ``getBookSource(tag)?.let{}`` 查不到源就**什么都不做**——表现为静默无响应，
  极难排查。所以本模块的任何调用方都必须传原文，别图省事传库里的键。
- ``key`` 四种格式：``关键字`` 从搜索开始 / ``发现::<URL>`` 从发现页开始 /
  ``++<URL>`` 从目录页开始 / ``--<URL>`` 从正文页开始（拼装在 `core/debug_keys`，
  那里是唯一一份；本模块只消费拼好的 key）
- 响应是一串带 ``[mm:ss.SSS]`` 相对耗时前缀的文本消息，对端跑完主动关闭
  （``CloseReason`` "调试结束"）

本模块做两件事：

1. **调试 WS**：收事件 → 聚合成 steps[] → 抓页面补 pages[]，产出与
   ``core/jvm_debug`` 那条链的结果，供前端抽屉直接消费。
2. **App 的 HTTP 接口**（见下方「HTTP 接口」一节）：问 App 有没有某个源、
   把源推过去。用来把「调试 WS 对未知 tag 静默无响应」这个坑变成可判定的状态。
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import js_hints, page_layer
from core import quality as Q
from core.fetch import fetch_ex, parse_source_header
from core.urls import RuleCarrier, abs_url

# ------------------------------------------------------------------ 常量

#: 调试 WebSocket 的路径（App 的 ``BookSourceDebug`` 固定路由）
WS_PATH = "/bookSourceDebug"
#: App 的 HTTP 端口(1122) + 1。App 通知栏里显示的是 HTTP 地址，别拿它当 WS 端口
DEFAULT_DEBUG_PORT = 1123
#: 建立 TCP 连接的等待上限（秒）。局域网内连不上会很快拒连，不用等太久
CONNECT_TIMEOUT = 10
#: 单帧等待上限（秒）。对端跑完会主动 close，这里只是兜底
RECV_TIMEOUT = 20
#: 最多抓几个页面。**这个上限是按「去重后的 page_id 个数」算的，不是按段数**：
#:   - 关键字模式：搜索 / 详情 / 正文 → 3 个 id（目录页与详情页共用 detail，见下）
#:   - 发现模式：发现 / 详情 / 正文 → 3 个 id（同样是 3，正文页不会被挤掉。
#:     发现页→详情页→目录页→正文页 是 4 个段，但目录页仍与详情页共用 detail）
#: 但**余量为零**：若将来有人把 ``PAGE_IDS["toc"]`` 拆成独立 id，发现模式就会
#: 出现第 4 个 id，而 ``fetch_debug_pages`` 的上限判断在循环**开头**——被丢掉的
#: 恰恰是排在最后的正文页（最不该丢的一页）。改 ``PAGE_IDS`` 前先看
#: ``tests/test_app_debug.py:TestFetchPages`` 里的两条页面数用例。
MAX_PAGES = 3

#: App 的段名 → ``steps[].name``。抽屉的 STEP_LABELS 认的就是这 5 个名字
#: （``explore`` 是本次新增的第 5 个），拼错会退化成显示原始 name
#: （不影响功能，但没必要）
SEGMENT_NAMES = {
    "搜索": "search",
    "发现": "explore",
    "详情": "bookUrl",
    "目录": "toc",
    "正文": "content",
}

#: ``steps[].name`` → ``pages[].id``。**目录页与详情页共用 detail**：Legado 在
#: ``ruleBookInfo.tocUrl`` 为空时复用 book URL 解析目录（Debug.kt:318-322），
#: 两者本就是同一个页面的可能性最大；共用后最多正好 3 页，正文页不会被挤掉。
#:
#: **发现页必须单独一个 id，不能并进 detail**：发现页是分类/榜单页，详情页是
#: 某本书的页，两者是**不同的 URL**。共用 id 的话 ``quality.new_page`` 的
#: 「先到先得」会让先抓到的发现页 HTML 顶掉详情页（或反过来），抽屉里两页都
#: 失真——那正是「看源码改规则」失去地基。多出的这一个 id 不破 MAX_PAGES，
#: 因为发现模式里没有搜索段（理由见 MAX_PAGES 的注释）。
PAGE_IDS = {
    "search": "search",
    "explore": "explore",
    "bookUrl": "detail",
    "toc": "detail",
    "content": "chapter",
}

#: ``pages[].id`` → 「看这一页的时候要拿到什么」。与前端 `STEP_WANT` 是同一套语义，
#: 但**层本身只有这一份判据**（`core/page_layer.py`）——前端只渲染 `pages[].page_layer`。
WANT_OF_PAGE = {
    "search": "list",
    "explore": "list",
    "detail": "link",
    "chapter": "text",
}


def want_of_page(page_id: str, source_type: int = 0) -> str:
    """这一页要看「有没有什么」：正文页在图片 / 音频 / 文件类源上要的是媒体而不是文字。"""
    if page_id == "chapter" and source_type in (1, 2, 3):
        return "media"
    return WANT_OF_PAGE.get(page_id, "")


# ------------------------------------------------------------------ 正则

#: App 给每条消息加的 ``[mm:ss.SSS]`` 相对耗时前缀
_PREFIX_RE = re.compile(r"^\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]\s*")
#: 段起始：``︾开始解析搜索页`` / ``︾开始解析发现页``
_START_RE = re.compile(r"^︾开始解析(搜索|发现|详情|目录|正文)页")
#: 段结束：``︽搜索页解析完成`` / ``︽发现页解析完成``
_DONE_RE = re.compile(r"^︽(搜索|发现|详情|目录|正文)页解析完成")
#: 抓取成功：``≡获取成功:https://...``
_URL_RE = re.compile(r"^≡获取成功[:：](.+)$")
#: 正文规则为空时 App **不发请求**，只在事件流里打这一行就返回章节链接
#: （``WebBook.getContentAwait``：``content.isNullOrEmpty()`` →
#: ``Debug.log("⇒正文规则为空,使用章节链接:${bookChapter.url}")`` → return）。
#: 这一行是正文页 URL 的**唯一来源**，也是补抓的入口：规则为空恰恰是用户
#: 最需要看正文页源码的时刻（要从零写规则），不补抓这一页，抽屉里的
#: 整页源码 / 候选 / AI 提议就全部失效。
_EMPTY_CONTENT_RE = re.compile(r"^⇒正文规则为空.*?章节链接[:：](.+)$")
#: 入口事件：``⇒开始搜索关键字:我`` / ``⇒开始访目录页:<URL>`` /
#: ``⇒开始访问发现页:<URL>``（发现是「访问」而不是「访」，故 ``问`` 可选）
_ENTRY_RE = re.compile(r"^⇒开始(?:搜索关键字|访(?:问)?(搜索|发现|详情|目录|正文)页)")
#: 统计行前缀（``◇目录总数:108``）
_STAT_MARK = "◇"

#: 空 content 规则短路的判定文案（`build_steps` 用）。收成常量：测试逐字断言，
#: 别两处各写一份字符串
EMPTY_CONTENT_REASON = (
    "正文规则为空：App 拿章节链接当正文，没验证任何取值，补上规则再重新调试本步"
)
#: 正文取到整页 HTML（选择器写成了 `body@html` 之类）时的原因文案
FULL_PAGE_CONTENT_REASON = (
    "正文取到的是整页 HTML——选择器选中了文档本身"
    "（如 body@html），不是正文；换成指向正文容器的规则"
)
#: 目录条目取不到链接时的原因文案（上游 `BookChapterList` 拿 baseUrl 顶上）
CHAPTER_URL_FALLBACK_REASON = (
    "章节链接没取到：App 用目录页地址顶上了，"
    "点进去看到的是目录而不是正文；检查 chapterUrl"
)
#: 列表段条目全指向站点首页时的原因文案（容器选到了导航栏）
HOME_ENTRY_REASON = (
    "解析出的条目都指向站点首页——容器选到了导航栏/页脚，不是书/章节列表；"
    "换成包住每条结果的那层"
)
#: 上游目录段的兜底记号（`⇒目录N未获取到url,使用baseUrl替代`）——它出现说明
#: **有**章节条目没取到 url，不等于全部没取到。**这不是错误行**，上游照常往下走、
#: 章节照样建出来，只是那一条 url 指向目录页本身。
_CHAPTER_URL_FALLBACK_RE = re.compile(r"^⇒(?:目录|一级目录)\d+未获取到url")
#: 目录总数（与兜底行一起判「全丢」还是「个别丢」）
_CHAPTER_TOTAL_RE = re.compile(r"^◇目录总数[:：](\d+)")


def content_output(values: List[str]) -> str:
    """正文段「取到的正文」= `┌获取正文内容` 之后那条 `└` 行起的后续内容。

    上游 `BookContent` 的记账（`needSave=false` 这条调试路径）：
    ``Debug.log("┌获取正文内容")`` 然后 ``Debug.log("└\\n$contentStr")``——
    正文全文就在这一段里，直到下一个事件记号为止。**别去读 pages[].html**：
    那是材料（页面本身），不是规则产出（实测同页两者一个 19KB 一个 1.5KB）。
    """
    marker = "┌获取正文内容"
    for i, line in enumerate(values):
        if str(line).strip() != marker:
            continue
        if i + 1 >= len(values):
            return ""
        first = str(values[i + 1])
        if not first.startswith("└"):
            return ""
        out = [first[1:]]
        for nxt in values[i + 2 :]:
            if str(nxt)[:1] in "┌◇≡⇒︾︽":
                break
            out.append(str(nxt))
        return "\n".join(out).strip()
    return ""


def _content_is_full_page_placeholder(values: List[str]) -> bool:
    """`html@html` 那种**开头就是文档声明**的取法——材料没到也能认出来。

    真正的「取到整页」判定要拿材料当锚（见 `looks_like_full_page` 与
    `jvm_debug._reject_full_page_content`）；这里只是**不依赖材料**的那一小半。
    """
    head = str(content_output(values) or "").lstrip()[:200].lower()
    return head.startswith("<!doctype") or head.startswith("<html")


def nav_texts(material: str, limit: int = 8) -> List[str]:
    """材料里**页面框架**的链接文字（页头导航那几条）。

    做法：取文档前段（页头/导航通常在最前）里 `<a>` 的可见文本，短的才算
    （「首页」「排行」「分类」这种）。**不背词表**——换站点也成立，判据来自同一份材料。
    """
    from bs4 import BeautifulSoup

    try:
        soup = BeautifulSoup(str(material or "")[:20000], "html.parser")
    except Exception:
        return []
    out: List[str] = []
    for a in soup.find_all("a"):
        text = " ".join((a.get_text() or "").split())
        if 1 <= len(text) <= 8 and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def looks_like_full_page(text: str, material: str = "") -> bool:
    """这段「正文」取到的其实是**整页**（选择器写成了 `body@html` 之类）。

    判据：**材料里页头导航那几条文字出现在正文里**。实测（2026-10-23 发发漫画正文页）：

    - `body@html` → 正文 2534 字符，含「大家都在搜 / 首页 / 排行 / 分类 / 观看记录」；
    - 正确规则 → 1761 字符，一条导航文字都没有。

    **不按长度比例判**（两组比值 0.12 vs 0.09，没有区分度），**不按标签判**
    （`@html` 已经把 `<a>`/`<div>` 剥成纯文本，两组都是 0），**不背导航词表**
    （换站点失效）——只拿材料自己的页头文字当锚。
    """
    body = str(text or "")
    if not body:
        return False
    hits = sum(1 for t in nav_texts(material) if t and t in body)
    return hits >= 3


#: webView 渲染失败段的可执行下一步（只指向动作，不解释机制）
RENDER_FAIL_TODO = "先试最新章节；不行就跑 scripts/jvm_login.py 人工过一次验证"

#: 错误行信号词。**只在事件文本行首匹配**，理由：
#:   - 正文全文也是一条事件，里面出现「失败」二字完全可能（小说情节），
#:     行首匹配不会命中它——正文那条以 ``└`` 开头
#:   - 代价是 ``≡获取失败:...`` 这类带标记的错误行识别不到，此时该段会落到
#:     ``unknown``（= 我们的判定不了），而不是被误判成 ``fail``。按「不误杀」
#:     的立场，这个方向的漏判是可接受的
ERROR_PREFIXES = (
    "✕",
    "✖",
    "❌",
    "×",
    "异常",
    "错误",
    "失败",
    "Error",
    "error",
    "Exception",
    # Rhino 抛错时 App 会把异常栈打过来，首行是异常类全名（如
    # ``java.lang.NullPointerException``）。**只认 java./javax. 这两个包前缀**：
    # 再宽的 ``com.`` / ``org.`` 收益极小（栈里那些 ``at ...`` 行不是首行），
    # 却会凭空多出误判成 fail 的机会——按「不误杀」的立场不划算
    "java.",
    "javax.",
    # **例外**：``com.script.ScriptException`` 是**引擎侧规则求值失败**的固定首行
    # （Rhino 包的异常，不是站点内容）。不认它，段会落到 ``unknown``，
    # 界面只说「该段没有解析完成信号」——而真原因（模型编了个不存在的 java 函数）
    # 就躺在同一段的值里，等于把原因吞了（实测 2026-10-30 生成链正文段：
    # ``Cannot find function getPageUrl``，判 unknown，两次重试都没拿到这条线索）。
    "com.script.ScriptException",
    # **App 自己的异常**：``io.legado.app.exception.ContentEmptyException`` 这类
    # 首行就是它，而上面那条「不加 com./org.」把自家包也漏在外面了。实测
    # 2026-09-20（S5-A1）：正文段真抛了 ContentEmptyException，段却判成
    # **unknown**——一段真出错的结果被读成「我们没测出来」，比没有结论更坏。
    # 这个前缀**窄到就是 App 自己**（不是笼统的 com./org.），误杀面可以忽略。
    "io.legado.app.",
)

#: 空事件流的提示。零事件几乎只有两种原因，直接写清楚，省得下一个人重新踩
_ZERO_EVENT_HINT = (
    "App 没有推出任何事件。最常见的原因是 tag 与 App 里的书源对不上——"
    "tag 必须用导入原文 bookSourceUrl（规范化过的 URL 对不上时会静默无响应）；"
    "其次是 key 格式不合法。"
)

# ------------------------------------------------------------------ HTTP 接口
# App 的 Web 服务（同一个 KtorServer）除了调试 WS，还开着一组 HTTP 接口，
# 端口 = WS 端口 - 1（WebService.kt:166 起 WS 用的就是 webPort + 1）。
#
# 为什么需要它们：调试 WS 的 tag 是拿去 App 库里**精确匹配** bookSourceUrl
# （BookSourceDao.kt:277），App 里没有这个源时 `getBookSource(tag)?.let{}`
# 什么都不做——表现为静默无响应。有了 HTTP 侧，「App 里有没有这个源」就能
# 明确问出来，也能把源直接推进去，省掉
# 「保存 → 导出 → 扫码 → App 导入 → 才轮到调试」的整圈往返。
#
# 依据 legado-with-MD3：
#   KtorServer.kt:57            POST /saveBookSource   body = 单个书源裸 JSON
#   KtorServer.kt:121           GET  /getBookSource?url=<bookSourceUrl>
#   BookSourceController.kt:33  @Insert(onConflict = REPLACE) → 推送是幂等的
#   ReturnData.kt               {isSuccess, errorMsg, data}
#: App 的 HTTP 端口（= 默认 WS 端口 1123 - 1）
DEFAULT_HTTP_PORT = 1122
#: HTTP 侧的等待上限（秒）。局域网内不通会很快拒连
HTTP_TIMEOUT = 8


def http_port_for(ws_port: Optional[int]) -> int:
    """WS 端口 → HTTP 端口。传 0/None 时按默认值推。"""
    port = int(ws_port or 0)
    return (port - 1) if port > 1 else DEFAULT_HTTP_PORT


def _app_http(
    host: str,
    path_and_query: str,
    ws_port: Optional[int],
    data: Optional[bytes] = None,
    timeout: int = HTTP_TIMEOUT,
) -> dict:
    """调一次 App 的 HTTP 接口，返回解析后的 ReturnData。

    连不上/超时/返回不是 JSON 都会抛——调用方决定怎么翻译成给用户的话。
    """
    base = "http://%s:%d" % (str(host or "").strip(), http_port_for(ws_port))
    req = urllib.request.Request(
        base + path_and_query,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    parsed = json.loads(raw) if raw.strip() else {}
    if not isinstance(parsed, dict):
        raise ValueError("App 返回的不是预期结构: %s" % raw[:200])
    return parsed


def push_source(
    host: str, source: Dict[str, Any], ws_port: Optional[int] = None, timeout: int = 15
) -> Tuple[bool, str]:
    """把书源推进 App 的库（幂等：App 侧 insert 是 REPLACE）。

    返回 ``(是否成功, 错误信息)``。名字或 URL 为空时 App 会拒绝，这里先拦一道，
    省得把「转换源失败」这种模糊报错丢给用户。

    **这会改动用户 App 里的数据**。边界是：只能在**用户主动发起调试、且明确确认
    之后**、由预检结论（App 里没有 / 是旧版本）决定要不要推；不得有后台的、没人
    触发或没问过用户的推送。「调试」和「往 App 里写」是两件事，别把后者做成
    前者的隐式副作用。
    """
    name = str((source or {}).get("bookSourceName", "") or "").strip()
    url = str((source or {}).get("bookSourceUrl", "") or "").strip()
    if not name or not url:
        return False, "源名称和 URL 不能为空"
    body = json.dumps(source, ensure_ascii=False).encode("utf-8")
    try:
        d = _app_http(host, "/saveBookSource", ws_port, data=body, timeout=timeout)
    except Exception as e:
        return False, "推送失败（%s: %s）" % (type(e).__name__, e)
    ok = bool(d.get("isSuccess"))
    return ok, "" if ok else str(d.get("errorMsg") or "App 未接受该源")


def app_get_source(
    host: str,
    source_url: str,
    ws_port: Optional[int] = None,
    timeout: int = HTTP_TIMEOUT,
) -> Optional[Dict[str, Any]]:
    """取 App 里那个源（按 ``bookSourceUrl`` 精确匹配）。没有则返回 None。

    连不上会抛异常——「连不上」和「连上了但没有这个源」是两件事，别合并。
    """
    q = urllib.parse.urlencode({"url": source_url or ""})
    d = _app_http(host, "/getBookSource?" + q, ws_port, timeout=timeout)
    if not d.get("isSuccess"):
        return None
    data = d.get("data")
    return data if isinstance(data, dict) else None


def app_has_source(
    host: str,
    source_url: str,
    ws_port: Optional[int] = None,
    timeout: int = HTTP_TIMEOUT,
) -> bool:
    """问 App 里有没有这个源。"""
    return app_get_source(host, source_url, ws_port, timeout=timeout) is not None


#: 比对 App 那份与本地这份时看哪些字段。
#:
#: **故意不用 ``loader.fingerprint()``**：它把整个 ``ruleSearch`` / ``ruleToc`` /
#: ``ruleContent`` 字典都算进哈希，而 App 存的是它自己的实体——Gson 会丢掉我们多给
#: 的键、补上它自己的默认值，字段集合本就不同，拿指纹比必然每次都判成「不同」。
#: 这里只比调试真正会跑到的、且双方都一定有的那几个字符串字段。
_COMPARE_FIELDS = (
    ("bookSourceName",),
    ("searchUrl",),
    ("exploreUrl",),
    ("ruleSearch", "bookList"),
    ("ruleSearch", "bookUrl"),
    ("ruleToc", "chapterList"),
    ("ruleToc", "chapterUrl"),
    ("ruleContent", "content"),
)


def _field_of(source: Any, path: Sequence[str]) -> str:
    """按路径取字段，统一成 ``strip`` 过的字符串。

    缺字段、``None``、空串三者等价（App 那边没设过的字段可能直接不出现）。
    非字符串要兜住：这些字段来自外部 JSON，脏值不能让它抛。
    """
    cur: Any = source
    for key in path:
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(key)
    return "" if cur is None else str(cur).strip()


def _rules_equal(ours: Any, theirs: Any) -> bool:
    """两边的规则字段是否一致。**误判方向偏保守**（见 preflight 的注释）。"""
    if not isinstance(ours, dict) or not isinstance(theirs, dict):
        return False
    return all(_field_of(ours, p) == _field_of(theirs, p) for p in _COMPARE_FIELDS)


def preflight(
    host: str, source: Any, ws_port: Optional[int] = None, timeout: int = HTTP_TIMEOUT
) -> Dict[str, Any]:
    """连 App 调试前的预检：把「静默无响应」拆成能对症下药的状态。

    ``source`` 传**完整书源 dict**（不只是 URL）——要比对 App 里那份的规则，
    好判断「App 里有，但是旧版本」这种情况。只传 URL 的话退化成 presence 检查。

    返回 ``{"state": ..., "error": "", "pushed_needed": bool}``，state 取值：

      - ``unreachable``：HTTP 侧就连不上。App 的「Web 服务」没开、IP 不对、
        或手机不在同一局域网。
      - ``missing``：连上了，但 App 库里没有这个源（调试 WS 会静默不响应）。
      - ``stale``：App 里有，但规则与本地这份不一致——**这条最坑**：直接调试跑的
        是 App 里的旧规则，结果看着正常、答的却不是你在改的东西。
      - ``ready``：连上了且规则一致，直接调试即可。

    ``error`` 为空串是常态（这三种都不是错误，是待处理的状态）；UI 只拿 state
    去决定动作，不要去讲 ``error`` 里那些机制——那是开发者视角。
    """
    if not str(host or "").strip():
        return {"state": "unreachable", "error": "没有填 App 的 IP", "detail": ""}
    source_url = (
        str((source or {}).get("bookSourceUrl", "") or "").strip()
        if isinstance(source, dict)
        else ""
    )
    if not source_url:
        return {
            "state": "unreachable",
            "error": "源没有 bookSourceUrl，无法调试",
            "detail": "",
        }
    try:
        theirs = app_get_source(host, source_url, ws_port, timeout=timeout)
    except Exception as e:
        # error 是给用户看的动作指引，detail 是原始异常。**别把异常类名混进
        # error**：那是开发者视角，前端只该展示「接下来做什么」。detail 留给
        # 前端记 console，异常不能无声无息地过去
        return {
            "state": "unreachable",
            "detail": "%s: %s" % (type(e).__name__, e),
            "error": "连不上 App。确认「Web 服务」已打开、手机与电脑在同一"
            "局域网、端口填的是 App 显示的 HTTP 端口。",
        }
    if theirs is None:
        return {"state": "missing", "error": "", "detail": ""}
    if not _rules_equal(source, theirs):
        return {"state": "stale", "error": "", "detail": ""}
    return {"state": "ready", "error": "", "detail": ""}


# ------------------------------------------------------------------ WS 客户端
# 它们对上的是 App 里那个 WebSocket 服务端，改错了本地验证不出来。


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    """读满 n 字节。对端关闭（读回空）时抛 ConnectionError。"""
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("连接被对端关闭")
        buf += chunk
    return buf


def _handshake(sock: socket.socket, host: str, port: int, path: str) -> None:
    """RFC6455 握手。响应首行不是 101 即抛 ConnectionError。"""
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        "GET %s HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)
    )
    sock.sendall(req.encode())
    # 读响应头（到 \r\n\r\n）
    head = b""
    while b"\r\n\r\n" not in head:
        head += sock.recv(1)
    text = head.decode("latin-1")
    if "101" not in text.split("\r\n")[0]:
        raise ConnectionError("握手失败：%s" % text.split("\r\n")[0])


def _send_text(sock: socket.socket, payload: str) -> None:
    """发包。客户端帧必须掩码（RFC6455 5.3），否则对端会直接断连。"""
    data = payload.encode("utf-8")
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    n = len(data)
    if n < 126:
        header = struct.pack("!BB", 0x81, 0x80 | n)
    elif n < 65536:
        header = struct.pack("!BBH", 0x81, 0x80 | 126, n)
    else:
        header = struct.pack("!BBQ", 0x81, 0x80 | 127, n)
    sock.sendall(header + mask + masked)


def _recv_frame(sock: socket.socket):
    """收一帧，返回 ``(opcode, payload_bytes)``。"""
    h = _recv_exact(sock, 2)
    opcode = h[0] & 0x0F
    masked = h[1] & 0x80
    n = h[1] & 0x7F
    if n == 126:
        n = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif n == 127:
        n = struct.unpack("!Q", _recv_exact(sock, 8))[0]
    mkey = _recv_exact(sock, 4) if masked else b""
    data = _recv_exact(sock, n) if n else b""
    if masked:
        data = bytes(b ^ mkey[i % 4] for i, b in enumerate(data))
    return opcode, data


def collect_debug_events(
    host: str, tag: str, key: str, port: Optional[int] = None, timeout: int = 60
) -> List[Dict[str, Any]]:
    """连上 App 跑一次调试，返回事件列表 ``[{"t": 秒, "text": 原文}, ...]``。

    ``t`` 取 App 前缀里的相对耗时（与 App 日志时间轴一致）；没有前缀时退回本地
    计时。``text`` 是**收到的原文**（含前缀）——聚合时再剥，这样 events 保留
    完整证据，values 又能按前端习惯去掉噪音。

    连不上 / 握手失败会抛异常（带原因），由调用方 decide 怎么呈现；
    正常结束（对端 close 或一段时间无新帧）返回已收到的事件。
    """
    host = str(host or "").strip()
    if not host:
        raise ValueError("缺少 App 的 IP")
    port = int(port or DEFAULT_DEBUG_PORT)
    if not 0 < port < 65536:
        raise ValueError("端口不合法：%s" % port)

    key = str(key or "").strip() or "我"
    events: List[Dict[str, Any]] = []
    # 连接超时单独给：局域网拒连/不可达时能快速失败，而不是让用户等满 timeout
    sock = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
    try:
        sock.settimeout(min(timeout, RECV_TIMEOUT))
        _handshake(sock, host, port, WS_PATH)
        _send_text(
            sock, json.dumps({"tag": str(tag or ""), "key": key}, ensure_ascii=False)
        )
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                opcode, data = _recv_frame(sock)
            except socket.timeout:
                break  # 一段时间没动静：当作结束（正常是收到 close 帧）
            except (ConnectionError, OSError):
                break  # 对端硬关闭（没发 close 帧）
            if opcode == 0x8:  # close：App 跑完主动关，正常路径
                break
            if opcode == 0x9:  # ping → 必须回 pong，否则对端会判死
                sock.sendall(struct.pack("!BB", 0x8A, 0x80) + os.urandom(4))
                continue
            if opcode == 0xA:  # pong
                continue
            text = data.decode("utf-8", "replace")
            events.append(_make_event(text, time.time() - t0))
    finally:
        sock.close()
    return events


def _prefix_seconds(match: "re.Match") -> float:
    """把 ``[mm:ss.SSS]`` 的匹配结果换成秒。"""
    minutes = int(match.group(1))
    seconds = int(match.group(2))
    milli = match.group(3) or "0"
    # 只取 3 位小数：``[00:01.5]`` 是 0.5 秒而不是 0.005 秒
    return minutes * 60 + seconds + int(milli.ljust(3, "0")[:3]) / 1000.0


def _make_event(text: str, fallback_t: float = 0.0) -> Dict[str, Any]:
    """组装一条事件（原文 + 相对耗时）。"""
    m = _PREFIX_RE.match(text)
    t = _prefix_seconds(m) if m else float(fallback_t)
    return {"t": round(t, 3), "text": text}


def _strip_prefix(text: str) -> str:
    """去掉 App 的 ``[mm:ss.SSS]`` 前缀，保留事件正文。"""
    return _PREFIX_RE.sub("", str(text or ""))


def is_error_line(text: str) -> bool:
    """该行是不是错误行（口径见 ``ERROR_PREFIXES`` 的注释）。**唯一一份判据**。

    公共的理由：事件线（``backend/api/job_timeline``）要知道该红哪一行，而这条判据
    **不许在前端抄第二份**（AGENTS #7 / #10）——两处各写一遍的后果不是报错，是同一个
    页面在两个通道判出不同结论。

    收**带 ``[mm:ss.SSS]`` 前缀的原文**：先剥前缀再比行首，所以段内已剥过前缀的行与
    账本里的引擎原文同结论（``_strip_prefix`` 对无前缀文本是恒等的）。
    """
    body = _strip_prefix(text)
    return bool(body) and body.startswith(ERROR_PREFIXES)


#: **可交给 AI 修复的错误白名单**（v1 只有一档：WAF 把非浏览器客户端的 TLS 握手掐了——
#: 实测 2026-10-30 发发漫画，引擎 okhttp 直连报 `SSLHandshakeException: connection closed`，
#: 同一 URL 走渲染路即通）。判据只回答「这类错值不值得让 AI 出手」，**不含修法**：
#: 修法在模型读的 skills 里（高频坑速查），所以加一档 = 这里加一词 + 一条契约断言，
#: 不新增归因文案（AGENTS #10：显示判据与任务体前置闸共用这一份）。
FIXABLE_ERRORS = ("javax.net.ssl.SSLHandshakeException",)


def is_fixable_error(text: str) -> bool:
    """错误行是否命中 AI 修复白名单。收带/不带 `[mm:ss.SSS]` 前缀的原文（同 ``is_error_line``）。"""
    return bool(text) and _strip_prefix(text).startswith(FIXABLE_ERRORS)


def _infer_entry_name(texts: Sequence[str]) -> str:
    """从入口事件猜段名（``⇒开始访目录页`` → toc）。

    只在**完全没有分段信号**时用作兜底：``--URL`` / ``++URL`` 这类单段运行，
    如果 App 没推 ``︾开始解析X页``（或我们漏收了），至少还能凭入口把段名定下来。
    """
    for text in texts:
        m = _ENTRY_RE.match(text)
        if m:
            # 「⇒开始搜索关键字」没有段名分组，它只可能是搜索
            return SEGMENT_NAMES.get(m.group(1) or "", "search")
    return ""


# ------------------------------------------------------------------ 聚合（纯逻辑）


def _split_segments(texts: Sequence[str]) -> List[Dict[str, Any]]:
    """按 ``︾开始解析X页`` / ``︽X页解析完成`` 把事件切成段。

    - 首段之前的事件（``⇒开始搜索关键字`` / ``⇒开始访目录页``）**归入第一段**：
      它们描述的就是这次运行从哪一段开始，天然属于紧随其后的那一段
    - **一个分段信号都没有时**（``--URL`` / ``++URL`` 的单段运行可能如此），
      全部事件归到一个段，段名从入口事件推断，推不出就按 ``content``
    - 段起始行与结束行都算本段的事件：这样 values 就是该段的完整流水，
      与实测抓到的文本块逐行对得上
    """
    segments: List[Dict[str, Any]] = []
    pending: List[str] = []  # 首个 ︾ 之前的事件
    for raw in texts:
        text = _strip_prefix(raw)
        m = _START_RE.match(text)
        if m:
            segments.append({"name": SEGMENT_NAMES[m.group(1)], "values": [text]})
            continue
        if segments:
            segments[-1]["values"].append(text)
        else:
            pending.append(text)

    if not segments:
        # 空事件流不产段：凭空造一个空的「正文」步会让抽屉显示一个假的正文步，
        # 调用方（run_app_debug）对零事件本来就有专门的提示
        if not pending:
            return []
        name = _infer_entry_name(pending) or "content"
        segments = [{"name": name, "values": list(pending)}]
    elif pending:
        # 浅拷贝后再拼：不改调用方持有的列表（与 verify.py 的附注处理同一纪律）
        segments[0]["values"] = list(pending) + segments[0]["values"]
    return segments


def engine_pages(raw: Any) -> Dict[str, str]:
    """把侧车里的 ``engine_html`` 收敛成 ``{url: 整页 HTML}``。

    **形状不对就整块丢掉并说一声**（与 :func:`matched_map` 同一条纪律，AGENTS #22）：
    它是「这一页是谁取的」的一条证据，不该把整个结果带走，也不该静默。
    单页超过 ``quality.MAX_PAGE_HTML_CHARS`` 再截一次——Kotlin 侧已经截过一道（更宽），
    两处上限不同是有意的（一个是传输、一个是展示）。

    **顺手剥掉 App 的 ``[mm:ss.SSS]`` 前缀**：payload 那一条是**事件消息**，App 给每条消息
    都加了耗时前缀（上游 ``Debug.kt`` 的 ``SimpleDateFormat("[mm:ss.SSS]")``），而这里
    存的是「整页 HTML」——不剥的话，抽屉里的「整页源码」以及生成链拿到的材料都以一个
    时间戳开头（实测 2026-09-21：``[00:09.530] <html lang="en-US"…>``）。
    ``matched_html`` 没有这个问题（它过 jsoup）。

    **这是第二道**：Kotlin 落侧车前已经剥过一次（``DebugService.EngineHtmlCollector`` 用
    ``EVENT_TIME_PREFIX_RE``，那道更严——只认 2 位分:2 位秒.3 位毫秒，与上游格式一致）。
    留着这一道是兜底，**别看到 Kotlin 剥过就删**。两侧形态与上游的对齐钉在
    ``tests/test_jvm_debug_contract.py``（AGENTS #22⑤）。
    """
    if not isinstance(raw, dict):
        if raw:
            print(
                "[app_debug] engine_html 形状不对（期望 {url: html}，实测 %s），已忽略"
                % type(raw).__name__,
                file=sys.stderr,
            )
        return {}
    out: Dict[str, str] = {}
    for url, html in raw.items():
        if not isinstance(html, str) or not html.strip():
            continue
        key = str(url).strip()
        if not key:
            continue
        clean = _PREFIX_RE.sub("", html, count=1)
        if clean.strip():
            out[key] = clean[: Q.MAX_PAGE_HTML_CHARS]
    return out


#: ``matched_html`` 的落库上限：命中的是**整棵子树**，一个 `<div>` 包住整页很常见。
#: 抽屉里是给人看的（还要能复制去改规则），几万字没有意义、只会把 tooltip 拖垮。
MAX_MATCHED_CHARS = 20000

#: 详情段子键（`bookUrl.<字段>`）→ 展示标签。字段名与 Kotlin 侧
#: `DebugService.MATCHED_INFO_FIELDS` 同一份词汇（逐词比对钉在
#: ``TestMatchedStepNameParity``）；顺序即拼接顺序。
BOOKINFO_FIELD_LABELS = (
    ("name", "书名"),
    ("author", "作者"),
    ("kind", "分类"),
    ("word_count", "字数"),
    ("last_chapter", "最新章节"),
    ("intro", "简介"),
    ("cover_url", "封面"),
    ("toc_url", "目录链接"),
)

#: 详情段逐字段拼接后的总上限（与单段 ``MAX_MATCHED_CHARS`` 同量级——8 个字段
#: 各自带子树，全放开会把材料页签拖垮）。超出在末尾写明，不静默吞。
MAX_INFO_MATCHED_CHARS = 20000


def _bookinfo_matched_html(per_step: Dict[str, str]) -> str:
    """把 ``bookUrl.<字段>`` 子键拼成一段展示 HTML（每个字段一个小节头）。

    详情段是**字段规则族**：用户改的是单个字段，他要核对的是「我改的这条规则
    命中了哪块」——逐字段小节头才答得出这个问题。某字段没命中就没键，那一节
    不出现（不造「未命中」节）。整段超长截断并写明。
    """
    parts: List[str] = []
    for field, label in BOOKINFO_FIELD_LABELS:
        html = per_step.get("bookUrl." + field)
        if not html:
            continue
        parts.append("【%s】%s" % (label, html))
    if not parts:
        return ""
    out = "\n".join(parts)
    if len(out) > MAX_INFO_MATCHED_CHARS:
        out = out[:MAX_INFO_MATCHED_CHARS] + "\n…（已截断：详情命中共 %d 字符）" % len(
            out
        )
    return out


#: 抓包条目的单条上限（Kotlin 侧也截过一道；这里是 Python 侧的第二道，防的是手改侧车）。
MAX_NET_BODY_CHARS = 256 * 1024


def network_entries(raw: Any) -> List[Dict[str, Any]]:
    """把侧车里的 ``network`` 收敛成 ``[{url, method, post_data, status, mime, body}]``。

    这是 L4 的材料（**这一页实际发过的接口请求**，`BrowserBridge.networkRequests` 挑的 XHR /
    Fetch）。**形状不对就整块丢掉并说一声**（与 :func:`engine_pages` / :func:`matched_map`
    同一条纪律，AGENTS #22）：它是证据，不该把整个结果带走，也不该静默——静默的后果是
    「L4 永远找不到接口」而没人知道是没人去抓。
    """
    if not isinstance(raw, list):
        if raw:
            print(
                "[app_debug] network 形状不对（期望数组，实测 %s），已忽略"
                % type(raw).__name__,
                file=sys.stderr,
            )
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        body = item.get("body")
        out.append(
            {
                "url": url,
                "method": str(item.get("method") or "GET").upper(),
                "post_data": str(item.get("post_data") or ""),
                "headers": ({str(k): str(v) for k, v in item["headers"].items()}
                            if isinstance(item.get("headers"), dict) else {}),
                "status": Q.safe_int(item.get("status"), 0),
                "mime": str(item.get("mime") or ""),
                "body": str(body)[:MAX_NET_BODY_CHARS] if isinstance(body, str) else "",
            }
        )
    return out


def matched_map(raw: Any) -> Dict[str, Dict[str, str]]:
    """把侧车里的 ``matched_html`` 收敛成 ``{url: {step: html}}``。

    **形状不对就整块丢掉并说一声**（AGENTS #22：跨语言的字段要在入口有一道显式闸门
    并留下日志）——它只是调试抽屉里的一块证据，不该把整个结果带走，也不该静默
    （静默的后果是"看规则命中了什么"永远空白而没人知道为什么）。
    超长按 :data:`MAX_MATCHED_CHARS` 截断，并在末尾写一行说明。
    """
    if not isinstance(raw, dict):
        if raw:
            print(
                "[app_debug] matched_html 形状不对（期望 {url: {step: html}}，实测 %s），"
                "已忽略" % type(raw).__name__,
                file=sys.stderr,
            )
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for url, per_step in raw.items():
        if not isinstance(per_step, dict):
            continue
        kept = {}
        for step, html in per_step.items():
            if not isinstance(html, str) or not html.strip():
                continue
            if len(html) > MAX_MATCHED_CHARS:
                # 明确用 LF（`os.linesep` 在 Windows 上是 CRLF，而全仓统一 LF）
                html = (
                    html[:MAX_MATCHED_CHARS]
                    + chr(10)
                    + "…（已截断：命中子树 %d 字符）" % len(html)
                )
            kept[str(step)] = html
        if kept:
            out[str(url)] = kept
    return out


def _entries_point_home(seg_structured: Any, url: str) -> bool:
    """这一段的结构化条目是不是全指向站点首页（判据在 `quality.entries_point_home`）。

    「站点根」从这一段的 URL 取：引擎取回的页面地址就是判断基准，不必另传配置。
    """
    from core.quality import entries_point_home

    if not isinstance(seg_structured, dict) or not seg_structured:
        return False
    items = seg_structured.get("items") or seg_structured.get("chapter_list") or []
    if not isinstance(items, list) or not items:
        return False
    rows = [{"url": it} if not isinstance(it, dict) else it for it in items]
    for row in rows:
        if "book_url" not in row and "chapter_url" not in row:
            row = {**row, "book_url": row.get("url", "")}
    return entries_point_home(rows, url)


def build_steps(
    events: Sequence[Any],
    matched: Optional[Dict[str, Dict[str, str]]] = None,
    structured: Optional[Dict[str, Any]] = None,
    runtime: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """**纯函数**：事件列表 → ``steps[]``（只做分段与判定，不抓页面）。

    ``matched``：``{url: {step: html}}``——**本机引擎**把每段规则命中的 DOM 记下来带回来
    （第三期 `matched_html` 回填）。按**每段自己的 url + 段名**取，
    所以分段语义只有这一份（Kotlin 那边只记 URL，不认段）。

    ``structured``：``{"steps": {step: {字段: 值}}, "v": 版本, "fails": [...]}``——
    第四期结构化采集（形状闸门 :func:`structured_map`）。按**段名**直接取（Kotlin 侧
    采集时就按段记），与 ``matched`` 按 url 取不同——那是因为采集页本来就是按段的
    `︾开始解析X页` 事件配的 URL。

    ``runtime``：L3 运行时形状（形状闸门 :func:`runtime_map`）——只对正文页武装采集，
    挂在正文步上（L3 源「看运行时形状 → 生成正文图片规则草稿」的材料）。

    ``events`` 可以是 ``collect_debug_events`` 的返回值（``{"t","text"}``），
    也可以是裸文本列表——聚合只用到文本，这样测试不必构造事件字典。

    每段产出与调试那条链完全同形的 step（经
    ``quality.Judgement.as_step_dict`` 摊平，**不在这里抄一份字典字面量**）：
      - ``name``：search / explore / bookUrl / toc / content
        （``explore`` 只在 key 为 ``发现::<URL>`` 时出现，见 ``SEGMENT_NAMES``）
      - ``verdict``：段内有错误行 → fail；有 ``︽X页解析完成`` → pass；否则 unknown
      - ``values``：该段内所有事件原文（已去耗时前缀，保留 ┌/└ 成对结构）
      - ``url``：段内 ``≡获取成功:<URL>`` 的 URL（没有则空）
      - ``matched_html``：本机引擎那一路带回来的命中 DOM（没有则空串——设备 WS 只推文本）
      - ``structured``：本机引擎的结构化字段结果（没有则缺省——设备通道没有）
      - ``notes``：该段里的 ``◇`` 统计行
    """
    texts = [(_event_text(e)) for e in (events or [])]
    steps: List[Dict[str, Any]] = []
    for seg in _split_segments(texts):
        values = seg["values"]
        name = seg["name"]
        done = ""
        error = ""
        for line in values:
            if _DONE_RE.match(line):
                done = line
            elif not error and is_error_line(line):
                error = line
        notes = [v for v in values if v.startswith(_STAT_MARK)]
        url = _first_url(values)
        #: 调用方可能已过 `structured_map` 闸门（结果是 ``{段名: {字段: 值}}``），
        #: 也可能直接给侧车的原样（``{steps: …}``）——两种都认，判据不靠调用约定
        _st = structured or {}
        seg_structured = (_st.get(name)
                          or (_st.get("steps") or {}).get(name) or {})
        evidence = Q.build_evidence(values)
        if error:
            # reason 只取前 200 字符：完整的错误行仍在 values 里，
            # 但失败原因要能一眼看完，不能是一条 2000 字的 Java 栈
            j = Q.Judgement(Q.VERDICT_FAIL, error[:200], Q.SHAPE_TEXT, notes, evidence)
            if "webview_render_failed" in error:
                # 渲染失败只留一段 Java 栈 = 用户只知道「坏了」却不知道下一步
                # （与生成链 strengthen-hint 同一纪律：只指向动作，不解释机制）
                j = Q.Judgement(
                    j.verdict, j.reason, j.shape, notes + [RENDER_FAIL_TODO], j.evidence
                )
        elif any(_CHAPTER_URL_FALLBACK_RE.match(v) for v in values):
            # `chapterUrl` 取不到时上游拿目录页地址顶上。**个别条目**兜底是警告，
            # **全部条目**兜底才是规则错误：前者目录已经拿到了，整段判 fail 会
            # 把「第 310 条是分卷标题」误报成「整章目录坏了」。
            fallback_lines = [v for v in values if _CHAPTER_URL_FALLBACK_RE.match(v)]
            total = 0
            for note in notes:
                m = _CHAPTER_TOTAL_RE.match(note)
                if m:
                    total = Q.safe_int(m.group(1), 0)
            chapters = []
            if isinstance(seg_structured, dict):
                chapters = seg_structured.get("chapters") or []
            real_urls = [str(row.get("chapter_url") or "").strip()
                         for row in chapters if isinstance(row, dict)]
            base = str(url or "").rstrip("/")
            base_path = base.split("://", 1)[-1].split("/", 1)[-1]
            base_path = "/" + base_path if base_path else "/"
            real_urls = [u for u in real_urls
                         if u and u.rstrip("/") != base
                         and u.rstrip("/") != base_path.rstrip("/")]
            if total:
                # 全量目录数优先：结构化 chapters 只留前 20 条样本，不能拿样本判全丢。
                all_missing = len(fallback_lines) >= total
            elif chapters:
                all_missing = not real_urls
            else:
                all_missing = True
            if all_missing:
                j = Q.Judgement(
                    Q.VERDICT_FAIL,
                    CHAPTER_URL_FALLBACK_REASON,
                    Q.SHAPE_TEXT,
                    notes,
                    evidence,
                )
            else:
                warning = ("部分章节链接未取到（%d 条），已用目录页地址兜底；"
                           "检查 chapterUrl" % len(fallback_lines))
                j = Q.Judgement(
                    Q.VERDICT_PASS, "", Q.SHAPE_TEXT, notes + [warning], evidence
                )
        elif any(_EMPTY_CONTENT_RE.match(v) for v in values):
            # **空 content 规则的短路不许判 pass**：App 会直接拿章节链接当正文
            # （上游 WebBook.getContentAwait），事件里照样有「︽正文页解析完成」——
            # 原判据下这是一次 0.1 秒的「通过」，但整页没抓、什么都没验。
            # unknown + 说清原因与下一步（AGENTS #4：原因要一路走到用户眼前）
            j = Q.Judgement(
                Q.VERDICT_UNKNOWN, EMPTY_CONTENT_REASON, Q.SHAPE_TEXT, notes, evidence
            )
        elif (
            name in ("search", "explore", "toc")
            and _entries_point_home(seg_structured, url)
        ):
            # **容器选到导航栏不许判 pass**：`.nav .a1` 这种规则语法完全成立，引擎
            # 照样报「解析完成」，只是每条链接都是站点根——点进去回到首页。条数还
            # 可能比正确容器更多（实测 2026-10-27：导航 4 条 vs 真结果 1 条），
            # 所以「看条数」的判据抓不住，只能看链接指向哪里。
            j = Q.Judgement(
                Q.VERDICT_FAIL, HOME_ENTRY_REASON, Q.SHAPE_TEXT, notes, evidence
            )
        elif name == "content" and _content_is_full_page_placeholder(values):
            # **取到整页 HTML 也不许判 pass**：`body@html` 这类规则「选中」了文档本身，
            # 引擎照样报「正文页解析完成」。这是**规则错误**（不是无法判断），判 fail。
            # 判据要拿材料当锚，而材料在这一步之后才有——所以真正的判定在
            # `jvm_debug._reject_full_page_content`；这里只兜住**开头就是文档声明**那种
            # （`html@html`：材料还没到也能认出来）。
            j = Q.Judgement(
                Q.VERDICT_FAIL, FULL_PAGE_CONTENT_REASON, Q.SHAPE_TEXT, notes, evidence
            )
        elif done:
            j = Q.Judgement(Q.VERDICT_PASS, "", Q.SHAPE_TEXT, notes, evidence)
        else:
            j = Q.Judgement(
                Q.VERDICT_UNKNOWN, "该段没有解析完成信号", Q.SHAPE_TEXT, notes, evidence
            )
        # 卡片上那行小字：优先失败原因，其次 j.notes（含分支追加的警告），最后才是
        # 条数；用局部 notes 会漏掉「部分章节链接兜底」这类警告。
        detail = j.reason or ("；".join(j.notes) if j.notes else "%d 条事件" % len(values))
        #: 只有**引擎错误行**命中白名单才算可修——其它 fail 分支（章节链接兜底、
        #: 整页 HTML…）是规则病，栈不存在，AI 也没有可读的东西
        fixable = bool(error) and is_fixable_error(error)
        # 详情段命中是**字段子键**（`bookUrl.<字段>`，Kotlin 逐字段记）：
        # 拼成带小节头的一段展示 HTML；单规则段照旧按段名直取
        per_step = (matched or {}).get(url) or {}
        if name == "bookUrl":
            step_matched = _bookinfo_matched_html(per_step)
        else:
            step_matched = per_step.get(name, "")
        steps.append(
            j.as_step_dict(
                name,
                url=url,
                page_id=PAGE_IDS.get(name, ""),
                values=values,
                # 取不到就是空（设备通道、或引擎没回填）
                matched_html=step_matched,
                detail=detail,
            )
        )
        #: 白名单命中的引擎错误行——工作台的 [AI修复] 按钮与任务体前置闸都读这一键
        #: （`as_step_dict` 的口径不收新参数，照下面 `structured` 的同款补法）
        steps[-1]["fixable"] = fixable
        if name == "content" and any(_EMPTY_CONTENT_RE.match(v) for v in values):
            steps[-1]["probe_only"] = True
            steps[-1]["detail"] = ""
            steps[-1]["reason"] = ""
        # 结构化结果按**段名**直接取（Kotlin 采集时就按段记）；没有就不设键——
        # 设备通道没有这份材料，消费方用 `step.get("structured")` 判存在，别信默认值
        step_structured = (structured or {}).get(name)
        if step_structured:
            steps[-1]["structured"] = step_structured
        else:
            # 该段没采成：Kotlin 的 fails 是带段名的（`search 段…` / `toc 段…`，
            # 整段失败不带前缀），归到对应段的 notes——「摘要为什么回落事件行」
            # 要走到用户眼前，不静默（AGENTS #4）。步进顺序与 Kotlin 写入顺序一致。
            fails = [str(f) for f in ((structured or {}).get("_fails") or [])]
            mine = [f for f in fails if f.startswith(name + " ")]
            if (
                not mine
                and fails
                and not any(
                    f.startswith(s + " ") for s in SEGMENT_NAMES.values() for f in fails
                )
            ):
                mine = fails  # 整段失败：每段都该知道自己没采成
            if mine:
                steps[-1]["notes"] = list(steps[-1]["notes"]) + [
                    "结构化采集没采成：" + f for f in mine
                ]
                steps[-1]["has_notes"] = True
        # L3 运行时形状挂在**正文步**（采集只对正文页武装——形状是这次正文页上的
        # params 观测）。没有就不设键：设备通道没有这份材料，消费方用键存在性判断。
        if name == "content" and runtime:
            steps[-1]["runtime"] = runtime
    return steps


#: ``structured`` 的形状闸门（第四期）。**形状不对整块丢掉并打日志**（与
#: :func:`matched_map` / :func:`engine_pages` 同一条纪律，AGENTS #22②）：
#: 它是给前端摘要与 Agent 验收用的材料，不该把整个调试结果带走，也不该静默
#: ——静默的后果是「摘要一直回落事件行解析」而没人知道为什么。
#: 结构化的单字段长度预算：**不是给 prompt 的证据截断**。AI 需要完整正文/标题等
#: 实测值时，这个上限不能让侧车先砍成半截。只保留一个足够大的内存/结果体积保护，
#: 真正超出模型上下文时由 prompt 的全局预算显式报错。
STRUCTURED_STR_MAX = 50_000


def _structured_clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > STRUCTURED_STR_MAX:
        return value[:STRUCTURED_STR_MAX] + "…（已截断：共 %d 字符）" % len(value)
    return value


def structured_map(raw: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(raw, dict):
        if raw:
            print(
                "[app_debug] structured 形状不对（期望 {steps, v, fails}，实测 %s），已忽略"
                % type(raw).__name__,
                file=sys.stderr,
            )
        return {}
    steps = raw.get("steps")
    if not isinstance(steps, dict):
        if steps:
            print(
                "[app_debug] structured.steps 形状不对（期望 {段名：{字段：值}}，实测 %s），"
                "已忽略" % type(steps).__name__,
                file=sys.stderr,
            )
        return {}
    out: Dict[str, Any] = {}
    for step, fields in steps.items():
        if not (isinstance(fields, dict) and fields):
            continue
        kept: Dict[str, Any] = {}
        for key, value in fields.items():
            if isinstance(value, list):
                kept[str(key)] = [
                    {k: _structured_clip(v) for k, v in item.items()}
                    if isinstance(item, dict)
                    else _structured_clip(item)
                    for item in value
                ]
            else:
                kept[str(key)] = _structured_clip(value)
        out[str(step)] = kept
    # fails 要能走到用户眼前（AGENTS #4）：两个哨兵键随 steps 一起带出去，
    # `build_steps` 负责把它们并进对应段的 notes——整块丢掉的话「摘要一直回落
    # 事件行」就没人知道为什么。
    fails = raw.get("fails")
    if isinstance(fails, list) and fails:
        out["_fails"] = [str(f)[:200] for f in fails]
    return out


#: ``runtime`` 的形状闸门（L3 运行时形状采集）。**形状不对整块丢掉并打日志**（与
#: :func:`matched_map` / :func:`structured_map` 同一条纪律，AGENTS #22②）。
#: 它是给口袋漫画类 L3 源「看运行时形状 → 生成正文图片规则草稿」用的材料：
#: **只有形状没有值**——Kotlin 侧的采集表达式就只采类型/键名/计数（表达式原文
#: 钉在 ``TestRuntimeParity``），这里再兜一层：意外出现的键丢弃，键名疑似密钥的
#: 丢弃（与 :data:`core.agent_context.SECRET_KEY_RE` 同一套判据，防手改侧车）。
#: 空 dict = 没采（非正文页 / params 未就绪），调用方用键存在性判断。
RUNTIME_KEYS_MAX = 40
#: `globals` 最多留几个候选（与 Kotlin 侧 `RUNTIME_SHAPE_EXPR` 的 40 对齐）。
#: 超出由 `globals_dropped` 自报——**不许把「只列了前 N 个」说成「页面只有 N 个」**。
RUNTIME_GLOBALS_MAX = 40


def data_likeness(item: Dict[str, Any]) -> int:
    """候选数据源的「像数据」程度（越小越像数据）。**排序用，不删**。

    判据是结构事实，不是名字：
      - 数组里装着元素（`count > 0`）最像数据；
      - 对象按**函数值占比**排：纯值袋（`fn == 0`）最前，方法袋（键几乎全是函数）最后。
        占比而不是「是否全是函数」——实测踩过这个坑：`umami`（2 键全是函数）曾被排到
        `CMS`（10 键里 1 个函数、有数据字段）前面，方向正好反了。

    为什么只排序不删：有的站点把图片列表挂在**类实例**上（既有方法也有数据），
    删了就丢答案；排序可回退，删不可逆。
    """
    kind = str((item or {}).get("type") or "")
    if kind == "[object Array]":
        return 0 if int((item or {}).get("count") or 0) > 0 else 2
    fn = int((item or {}).get("fn") or 0)
    if fn == 0:
        return 1
    keys = (item or {}).get("keys")
    total = len(keys) if isinstance(keys, list) and keys else fn
    # 0（无函数）已经在上面返回，所以这里从占比映射到 3..13：占比越高越靠后
    return 3 + min(10, int(round(10.0 * fn / max(total, 1))))


def rank_globals(items: Any, limit: int) -> Tuple[List[Dict[str, Any]], int]:
    """把全局候选按「像数据」排序，取前 ``limit`` 条；返回 ``(保留, 被丢的条数)``。

    被丢的条数必须回传——只发前 N 条而不说「还有 K 条」，模型会把「没列出来」
    读成「不存在」（AGENTS #12）。
    """
    if not isinstance(items, list):
        return [], 0
    rows = [i for i in items if isinstance(i, dict)]
    rows.sort(key=data_likeness)
    return rows[: max(0, limit)], max(0, len(rows) - max(0, limit))


def runtime_map(raw: Any) -> Dict[str, Any]:
    from core.agent_context import SECRET_KEY_RE

    if not isinstance(raw, dict):
        if raw:
            print(
                "[app_debug] runtime 形状不对（期望 {params_type, keys, chapter_images}，"
                "实测 %s），已忽略" % type(raw).__name__,
                file=sys.stderr,
            )
        return {}
    out: Dict[str, Any] = {}
    params_type = str(raw.get("params_type") or "").strip()
    # params_type 必须是 `Object.prototype.toString` 的形状（[object X]）：
    # 布尔/数字混进来是侧车被手改的信号，丢弃
    if params_type.startswith("[object ") and params_type.endswith("]"):
        out["params_type"] = params_type
    keys = raw.get("keys")
    if isinstance(keys, list):
        out["keys"] = [
            str(k)[:60]
            for k in keys[:RUNTIME_KEYS_MAX]
            if str(k).strip() and not SECRET_KEY_RE.search(str(k))
        ]
    # 全局候选数据源（页面里所有对象/数组值的**形状**，不采值）。存在的意义：
    # 变量名叫什么**不能猜**——`params` 只是某个站点自己挂的名字（上游只注入
    # cache/source/java）。这里只转发事实（名字 + 类型 + 长度/键名），「哪个是图片」
    # 交给 AI 判。`globals_total` / `globals_dropped` 让「只列了前 N 个」可被看出来。
    globals_raw = raw.get("globals")
    if isinstance(globals_raw, list):
        items = []
        for rec in globals_raw[:RUNTIME_GLOBALS_MAX]:
            if not isinstance(rec, dict):
                continue
            name = str(rec.get("name") or "").strip()
            if not name or SECRET_KEY_RE.search(name):
                continue
            item: Dict[str, Any] = {
                "name": name[:60],
                "type": str(rec.get("type") or "")[:40],
            }
            count = rec.get("count")
            if isinstance(count, int) and not isinstance(count, bool):
                item["count"] = max(0, count)
            fn = rec.get("fn")
            if isinstance(fn, int) and not isinstance(fn, bool):
                item["fn"] = max(0, fn)
            ks = rec.get("keys")
            if isinstance(ks, list):
                item["keys"] = [
                    str(k)[:60]
                    for k in ks[:RUNTIME_KEYS_MAX]
                    if str(k).strip() and not SECRET_KEY_RE.search(str(k))
                ]
            # 函数签名（名字 + 形参个数）：解密站的解法是**调用**页面上的解密函数，
            # 而调用要知道参数个数。只采签名——不采函数体、不执行（`SECRET_KEY_RE`
            # 同一条判据：像密钥/口令的函数名不进提示词）。
            fns = rec.get("functions")
            if isinstance(fns, list):
                kept_fns = []
                for f in fns[:RUNTIME_KEYS_MAX]:
                    if not isinstance(f, dict):
                        continue
                    fname = str(f.get("name") or "").strip()
                    if not fname or SECRET_KEY_RE.search(fname):
                        continue
                    arity = f.get("arity")
                    kept_fns.append(
                        {
                            "name": fname[:40],
                            "arity": (
                                max(0, arity)
                                if isinstance(arity, int)
                                and not isinstance(arity, bool)
                                else 0
                            ),
                        }
                    )
                if kept_fns:
                    item["functions"] = kept_fns
            items.append(item)
        if items:
            out["globals"] = items
    for key in ("globals_total", "globals_dropped"):
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = max(0, value)
    ci = raw.get("chapter_images")
    if isinstance(ci, dict):
        kept_ci: Dict[str, Any] = {}
        for key in ("type", "count", "http", "blob", "sample_host"):
            if key in ci:
                kept_ci[key] = ci[key]
        if kept_ci:
            out["chapter_images"] = kept_ci
    # 页面变量的**键值形状**（类型 / 长度 / 首项前 80 字符）。两个消费方：
    # 提示词（让模型选对键）与快验（注入成 params 验语法）。
    # 含密钥的键照样丢（`SECRET_KEY_RE`，与 keys 同一条判据）。
    pv = raw.get("page_vars")
    if isinstance(pv, dict):
        vars_out: Dict[str, Any] = {}
        for name, rec in list(pv.items())[:RUNTIME_KEYS_MAX]:
            if not isinstance(rec, dict) or SECRET_KEY_RE.search(str(name)):
                continue
            one: Dict[str, Any] = {"type": str(rec.get("type") or "")[:40]}
            n = rec.get("n")
            if isinstance(n, int) and not isinstance(n, bool):
                one["n"] = max(0, n)
            first = rec.get("first")
            if isinstance(first, str) and first:
                one["first"] = first[:80]
            fl = rec.get("first_len")
            if isinstance(fl, int) and not isinstance(fl, bool):
                one["first_len"] = max(0, fl)
            vars_out[str(name)[:60]] = one
        if vars_out:
            out["page_vars"] = vars_out
    # 失败原因要走到用户眼前（AGENTS #4）：Kotlin 侧记的采集失败随键带出
    fails = raw.get("fails")
    if isinstance(fails, list) and fails:
        out["fails"] = [str(f)[:200] for f in fails[:5]]
    return out


def _event_text(event: Any) -> str:
    """从事件里取文本。兼容裸字符串（测试与手工构造的场景）。"""
    if isinstance(event, dict):
        return str(event.get("text", "") or "")
    return str(event or "")


def _first_url(values: Sequence[str]) -> str:
    """段内第一个 ``≡获取成功:<URL>`` 的 URL，没有则空串。"""
    for line in values:
        m = _URL_RE.match(line)
        if m:
            return m.group(1).strip()
    return ""


# ------------------------------------------------------------------ 页面抓取


def _fallback_content_url(step: Dict[str, Any], seg_url: Dict[str, str]) -> str:
    """正文段没有 ``≡获取成功`` 时，从「⇒正文规则为空,使用章节链接:」行找章节 URL。

    返回**绝对化后的原文形态**：章节链接是规则取的原文，可能相对、也可能自带
    ``,{...}`` 请求选项。绝对化必须只对 URL 主体做（App 的
    ``BookChapter.getAbsoluteURL`` 就是先切选项、绝对化、再拼回）——直接
    ``urljoin`` 会把选项当路径拼坏。选项原文拼回不做重序列化：这份 URL 还要
    回填 ``step.url`` 给「从此步重跑」当 App 的 key，App 端 ``AnalyzeUrl``
    自己会再解析它，保留原文最忠实。

    拿不到返回空串——不抛、不打 note：base（目录/详情段）也没有 URL 时连
    猜的资格都没有，硬 note 一句会让「正文页没抓」喧宾夺主。
    """
    for line in step.get("values", []):
        m = _EMPTY_CONTENT_RE.match(line)
        if not m:
            continue
        raw = m.group(1).strip()
        if not raw:
            continue
        carrier = RuleCarrier.parse(raw, strict=False)
        pure = carrier.selector
        base = seg_url.get("toc") or seg_url.get("bookUrl") or ""
        if not pure:
            continue
        absolute = abs_url(base, pure)
        if not absolute:
            continue
        tail = raw[len(pure) :] if carrier.options else ""
        return absolute + tail
    return ""


def fetch_debug_pages(
    steps: Sequence[Dict[str, Any]],
    source: Optional[Dict[str, Any]] = None,
    proxy: str = "",
    timeout: int = 15,
    engine_html: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """按 steps 抓页面，返回 ``pages[]``（与调试链同形状）。

    只抓「搜索页 / 详情页 / 正文页 / 发现页」各一个——按 ``page_id`` 去重后
    天然 ≤ ``MAX_PAGES`` 个（发现模式是 发现/详情/正文，关键字模式是
    搜索/详情/正文，不会同时出现；上限的余量分析见 ``MAX_PAGES`` 的注释）。

    ``engine_html``：**本机引擎已经交回来的整页**（``{url: 整页}``，来自侧车的
    ``engine_html``——App 手上那一份，过了它的 JS / cookie / UA）。有它就用它、
    **一个请求都不发**；没有才由我们补抓。每页记 ``origin``（``engine`` / ``fetch``），
    界面上要标出来：两份可能不是同一页，而「看源码改规则」正建立在这份材料上。

    **必须用书源自己的 header / charset**——与 verify.py 一致：不带书源头抓回来
    的 HTML 是失真的，「看源码改规则」就失去地基。

    **抓失败不抛**：App 那边的链路已经跑完了，一份页面抓不回来只该在对应 step
    的 notes 里说明，不能让整次调试的结果崩掉（用户要看的判定仍然是有效的）。
    """
    src = source or {}
    headers, header_why = parse_source_header(str(src.get("header", "") or ""))
    charset = str(src.get("charset", "") or "").strip()
    pages: Dict[str, Dict[str, Any]] = {}

    def _note(step: Dict[str, Any], text: str) -> None:
        step["notes"] = list(step.get("notes", [])) + [text]
        step["has_notes"] = True

    # 各段已知的请求 URL。正文段的 fallback（规则为空）要拿目录段的 URL 当
    # 绝对化 base——App 侧 ``AnalyzeUrl`` 的 baseUrl 恰是 ``book.tocUrl``，同构；
    # 目录段自己没有 URL 时退详情段（多数站的相对章节链接相对详情页也能解析）。
    seg_url = {
        str(s.get("name", "")): str(s.get("url", "") or "")
        for s in steps
        if s.get("url")
    }

    # 去重看**已尝试过的 URL**，不是「已登记的 page_id」。
    # 只看 page_id 的话，第一次抓超时（没登记）会让后面共用同一 URL 的步
    # **再抓一次**——实测详情页就是这样被抓了两遍，白等一个超时。
    tried: set = set()
    for step in steps:
        if len(pages) >= MAX_PAGES:
            break
        url = str(step.get("url", "") or "")
        # 正文规则为空：App 没请求过正文页，但章节链接就在事件流里——
        # 自己补上 URL 再抓。抓到就回填 step.url：抽屉的「整页源码」靠
        # page_id 找页面，而「从此步重跑」直接拿这个 URL 当 App 的 key。
        if not url and step.get("name") == "content":
            url = _fallback_content_url(step, seg_url)
            if url:
                step["url"] = url
        page_id = str(step.get("page_id", "") or "")
        if not url or not page_id or page_id in pages:
            continue  # 没抓到 URL / 该页已登记（如目录页与详情页同 id）
        if url in tried:
            # 同一个页面已经抓过（成功或失败），别重复抓——把结果共享给它
            for sid, p in pages.items():
                if p.get("url") == url:
                    step["page_id"] = sid
                    break
            continue
        tried.add(url)
        # 引擎已经交回来的那份：**一个请求都不发**（那是 App 手上的页面）
        if (engine_html or {}).get(url):
            Q.new_page(
                pages, page_id, url, engine_html[url], charset=charset, origin="engine"
            )
            continue
        # URL 可能自带 ``,{...}`` 请求选项（method/headers/body）——与 App 同一
        # 套语法，抓取前拆出来应用，否则带选项的链接会被当成 GET 发出去，
        # 抓回来的往往不是 App 看到的那份
        _carrier = RuleCarrier.parse(url, strict=False)
        fetch_url, opts = _carrier.selector, _carrier.options
        req_headers = dict(headers)
        opt_headers = opts.get("headers")
        if isinstance(opt_headers, dict):
            # 选项里的 header 覆盖源声明（对齐 AnalyzeUrl 的 putAll 次序）
            req_headers.update({str(k): str(v) for k, v in opt_headers.items()})
        method = str(opts.get("method", "") or "").strip().upper() or "GET"
        body = str(opts.get("body", "") or "")
        if method == "POST" and ("{{" in body or "<js>" in body or "@js:" in body):
            # body 里的模板/JS 只有 App（Rhino）求得了值：本地硬抓发出去的是
            # 字面量，拿回来的多半是参数错误页——不如明说，让用户连 App 看
            _note(
                step,
                "正文链接的 body 带未求值的模板/JS，本地抓不了这一页，请连 App 调试",
            )
            continue
        try:
            # 传 source：最多补抓 3 页，也该遵守源声明的 concurrentRate
            f = fetch_ex(
                fetch_url,
                headers=req_headers,
                charset=charset,
                proxy=proxy,
                source=source,
                method=method,
                body=body,
            )
        except Exception as e:
            _note(step, "页面抓取失败（%s），本步判定不受影响" % e)
            continue
        Q.new_page(
            pages,
            page_id,
            url,
            f.html,
            charset=charset,
            fetched_at=f.fetched_at,
            cached=f.cached,
            origin="fetch",
        )
    # **判层**（一份判据，两个消费者）：判完挂在 `pages[].page_layer` 上——
    # 前端只渲染它，生成链（`services/add_source`）判「这一段要不要引擎取」也读它。
    # 放在这里而不是两个消费者各判一遍：判据在两处必然漂（AGENTS #7/#8）。
    #
    # **判到 L2 / 判不了时会再看页面引用的那几份脚本**（`core/js_hints`）：站点把取数 /
    # 解密逻辑放 bundle 里时页面 HTML 上一个痕迹都没有——实测小爱漫画章节页就这么被判低
    # 了一档（2026-09-21）。**两条通道走同一个函数**，否则同一页会在抽屉与生成链里被判成
    # 两层；它只在轻判落在 L2 / 判不了时发生，L1 的页一次额外请求都不发。取脚本用
    # `fetch_ex`：**只读缓存模式照旧生效**（缓存里没有就跳过，并在证据里留一行原因）。
    src_type = Q.safe_int((source or {}).get("bookSourceType", 0))
    for page in pages.values():
        html = page.get("html") or ""
        mark = Q.interstitial_marker(html)
        broken = Q.browser_error_marker(html)
        if mark or broken:
            # **这份材料不是站点本身**。两种情形都不许当站点判层（按它判「有没有目标」、
            # 按它写规则都是假结论），但它们**不是一回事**，所以分开说：
            # 反爬拦截页还有「渲染时再过一次」那条路，浏览器错误页连站点都没碰到。
            # 抽屉与生成链读的都是这一格，而「界面上看不出这份材料是什么」正是
            # 2026-09-21/22 两次实测暴露的同一个隐患。
            why = (
                "拿到的是拦截页（%s）" % mark
                if mark
                else "拿到的是浏览器自己的错误页（%s）" % broken
            )
            page["page_layer"] = {
                "layer": "",
                "evidence": [],
                "stats": page_layer.page_stats(html),
                "has_wanted": None,
                "login_marker": "",
                "unsure": "这一页%s，不是站点本身——看源码与写规则都别用它" % why,
            }
            continue
        deep = js_hints.classify_with_scripts(
            html,
            want_of_page(str(page.get("id") or ""), src_type),
            str(page.get("url") or ""),
            fetcher=lambda u: fetch_ex(u, proxy=proxy).html,
        )
        page["page_layer"] = deep["verdict"]

    return list(pages.values())


# ------------------------------------------------------------------ 对外入口
def run_app_debug(
    host: str,
    source_url_raw: str,
    key: str,
    port: Optional[int] = None,
    timeout: int = 60,
    source: Optional[Dict[str, Any]] = None,
    proxy: str = "",
) -> Dict[str, Any]:
    """连 App 跑一次调试，返回与设备通道同形状的结果，供前端抽屉直接消费。

    返回 ``{"source": "app", "steps": [...], "pages": [...], "all_ok": bool,
    "events": [{"t": 秒, "text": 原文}], "error": ""}``。

    ``source_url_raw`` 必须是**导入原文** ``bookSourceUrl``（理由见模块头注释）；
    ``source`` 传完整书源 dict 时才会用上它自己的 header / charset 抓页面，
    不传也能跑（页面用默认头抓，可能与 App 看到的略有差异）。
    """
    out: Dict[str, Any] = {
        "source": "app",
        "steps": [],
        "pages": [],
        "all_ok": True,
        "events": [],
        "error": "",
    }
    host = str(host or "").strip()
    try:
        events = collect_debug_events(
            host, source_url_raw, key, port=port, timeout=timeout
        )
    except Exception as e:
        # 连不上/超时**不是 500**：端口、局域网、App 的「Web 服务」开关都是
        # 用户侧能自己修的事，错误信息里要把排查方向说清楚
        out["error"] = (
            "连不上 App 的调试端口 ws://%s:%s%s（%s: %s）。"
            "请确认：App 里已打开「Web 服务」、手机与电脑在同一局域网、"
            "端口填的是 App 显示的 HTTP 端口 + 1。"
            % (host or "?", port or DEFAULT_DEBUG_PORT, WS_PATH, type(e).__name__, e)
        )
        return out

    out["events"] = events
    if not events:
        out["error"] = _ZERO_EVENT_HINT
        return out

    steps = build_steps(events)
    try:
        pages = fetch_debug_pages(steps, source, proxy=proxy)
    except Exception as e:
        # 抓页面本就被设计成不抛（逐页 try）；这里是最后一道保险——
        # 绝不能因为「补证据」失败而把已经拿到的判定结果丢掉
        pages = []
        if steps:
            steps[0]["notes"] = list(steps[0]["notes"]) + ["页面抓取整体失败：%s" % e]
            steps[0]["has_notes"] = True
    out["steps"] = steps
    out["pages"] = pages
    # 页面渲染事实到这里才定：此刻写「这份材料能回答什么」（唯一判据在 page_layer）。
    page_layer.annotate_material_verdict(pages)
    # 同一口径：只有 fail 会让 all_ok 变 False（unknown 不算坏）
    out["all_ok"] = all(s["ok"] for s in steps)
    # 详情组一键填充建议内嵌进结果（与本机引擎同一条纪律，core.autofill.attach_autofill）
    from core.autofill import attach_autofill

    attach_autofill(steps, pages)
    return out
