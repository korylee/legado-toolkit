# -*- coding: utf-8 -*-
"""书源提取结果的质量判定。

设计要点
--------
1. **判定底线是「提取值非空 / 不报错」，不自创数值阈值。**
   Legado 的调试只判 ``contentStr.isBlank()``（BookContent.kt:203-205），
   全链路没有长度阈值；自创阈值会误杀短章节，与本仓库 checker 反复强调的
   「不误杀」原则相悖。
2. **启发式只产出 notes 附注，绝不改变 verdict。**
   这样「绿色即是真通过」，同时疑点不会被吞掉。
3. ``unknown`` 是我们的增量。Legado 把「解析为空」与「请求失败」都归为 Error
   （Debug.kt:290/294），也把「静态无法回放的 JS 规则」当普通失败；
   用工具的能力边界去判源的好坏是不对的。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.debug_result import step_of
from core.models import BOOK_SOURCE_TYPE_NAMES, anti_bot_marker_of

# ------------------------------------------------------------------ 三态

VERDICT_PASS = "pass"
VERDICT_FAIL = "fail"
VERDICT_UNKNOWN = "unknown"

#: 实测形态
SHAPE_TEXT = "text"
SHAPE_IMAGE = "image"
SHAPE_AUDIO = "audio"
SHAPE_MIXED = "mixed"
SHAPE_EMPTY = "empty"

# ------------------------------------------------------------------ 截断上限

#: 单页整页源码上限，超出置 truncated=true 并在 UI 标注
MAX_PAGE_HTML_CHARS = 1_000_000
#: 单个命中节点 HTML 上限
MAX_MATCHED_HTML_CHARS = 200_000
#: 命中节点最多回传几个（目录列表类规则会命中上百个；3 个够看出结构）
MATCHED_NODES_LIMIT = 3
#: 证据总量硬上限。这是唯一一道与调用方无关的保险
#
# 这里原本还有两个常量 `MAX_VALUE_CHARS`（单条提取值上限，= 0 表示不截断）与
# `VALUES_PREVIEW_LIMIT`（提取值最多回传几条），**都已删除**——它们只有定义与
# `__all__`，**全仓库零消费者**。两条决定仍在，只是不再以常量的形式存在：
#   - 正文全文不截断 → 由下面这条总量上限兜底（正文全文是核心产出）
#   - 回传条数 → 由总量上限 + `MATCHED_NODES_LIMIT` 共同约束
MAX_EVIDENCE_TOTAL_CHARS = 2_000_000

#: 「正文较短」阈值。取自 Legado 自身 BookContent.kt:194 的
#: ``if (contentStr.length < 500)``，不是我们自创的。**只用于产出附注。**
SHORT_CONTENT_CHARS = 500

#: 实测形态 -> 期望的 bookSourceType。注意没有 3：
#: Legado 的 3 是「只提供下载服务的网站」（BookSourceType.kt:8-11），不是视频
EXPECTED_SHAPE: Dict[int, str] = {0: SHAPE_TEXT, 1: SHAPE_AUDIO, 2: SHAPE_IMAGE}

#: judge_list_step 的步骤名。导出成常量是为了让调用方无法拼错——
#: 只有精确等于 "toc" 才启用 toc 语义（下载源豁免 / 章节数偏少附注），
#: 而 "TOC" 这种大小写笔误会把本该 unknown 的结果变成 fail。
STEP_SEARCH = "search"
STEP_BOOK_URL = "bookUrl"
STEP_TOC = "toc"

#: 结构性 HTML 标签。命中说明多半捞到了容器而不是正文（高精度信号）
STRUCT_TAG_RE = re.compile(
    r"<\s*(div|script|style|nav|header|footer|aside|table|ul|section|form)\b", re.I
)

#: 块级分隔符（用于 evidence.block_seps，仅展示）
_BLOCK_SEP_RE = re.compile(r"</?\s*(?:p|div|br|li|tr)\b", re.I)

#: HTML 标签
_TAG_RE = re.compile(r"<[^>]{0,200}>")

#: 中文字符（只用于统计展示，不参与判定）
_CJK_RE = re.compile(r"[一-鿿]")

#: 媒体形态的识别通道
_MEDIA_EXT: Dict[str, re.Pattern] = {
    SHAPE_IMAGE: re.compile(r"\.(?:jpe?g|png|webp|avif|gif|bmp)(?:\?|#|$)", re.I),
    SHAPE_AUDIO: re.compile(r"\.(?:mp3|m4a|aac|ogg|flac|wav|m4b)(?:\?|#|$)", re.I),
}
_MEDIA_TAG: Dict[str, str] = {SHAPE_IMAGE: "<img", SHAPE_AUDIO: "<audio"}

# ------------------------------------------------------------------ 正文形态（图片源）

#: 图片正文至少要有几张**完整图片地址**才算「读到了漫画正文」。单图长条章节是正常形态，
#: 下限取 1；占位图 / 多地址连写 / 只有相对路径这些「假通过」由前面的判据拦，不靠张数。
IMAGE_CONTENT_MIN = 1

#: 占位图 / 懒加载图：它们**不是**正文内容。只认具体文件名，不用宽泛的 "loading"，
#: 否则正常图片路径里恰好带 loading 也会被误杀。
_PLACEHOLDER_IMG_RE = re.compile(
    r"(?:pic_loading|loading\.(?:gif|png|jpe?g)|blank\.(?:gif|png|jpe?g)"
    r"|placeholder\.(?:gif|png|jpe?g)|(?:^|/)1x1\.)", re.I)

#: 「多条地址被拼进一条」的痕迹：分隔符没被拆开。``$xxx$`` 是这类站的典型分隔符
#: （发发漫画 / 733 漫画的 ``$qingtiandy$``），``|https://`` 是另一种连写形态。
_JOINED_URL_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\|\s*https?://")

#: ``<img src=...>`` 里的地址（引号可省，站点两种都写）
_IMG_SRC_RE = re.compile(r"""<img\b[^>]*\bsrc\s*=\s*["']?([^"'\s>]+)""", re.I)


def _app_selected_img_src(tag: str) -> str:
    """镜像上游 HtmlFormatter.formatImagePattern 的取图优先级。

    `data-src`/`src` 取**最后**出现的一个（正则 ``[^>]*`` 贪婪后回退到最后一处），
    两者都没有才取某个 `data-*`（属性名各异）。
    """
    m = list(re.finditer(r"""\s(?:data-src|src)\s*=\s*["']([^"']+)""", tag, re.I))
    if m:
        return m[-1].group(1).strip()
    d = list(re.finditer(r"""\sdata-[^=>\s]*\s*=\s*["']([^"']*)""", tag, re.I))
    return d[-1].group(1).strip() if d else ""


def _lazy_placeholder_reason(text: str) -> str:
    """`<img>` 真实地址在懒加载属性、但 App 会取到占位 src → 原因（空串=没问题）。

    **结构判据，不用站点词表**：只看「真实懒加载地址 ≠ App 会选中的 src」。
    这能拦住 `@html` 把 `<img data-original=真 src=占位>` 原样交出去的情况。
    """
    for tag in re.findall(r"<img\b[^>]*>", str(text or ""), re.I):
        chosen = _app_selected_img_src(tag)
        real = ""
        for attr in ("data-original", "data-lazy-src", "data-src"):
            mm = re.search(r"""\b%s\s*=\s*["']([^"']+)""" % attr, tag, re.I)
            if mm:
                real = mm.group(1).strip()
                break
        if real and chosen and real != chosen:
            return "图片真实地址在懒加载属性，但 App 会取占位 src（%s）" % chosen[:60]
    return ""


def content_urls(text: str) -> List[str]:
    """正文里出现的地址候选：``<img src>`` 与「裸地址行」两种形态都收。

    **两种都要认**（实测同一批样本）：发发漫画的解码规则产出 ``<img>`` 标签，
    松子漫画的静态规则产出 42 条**裸地址行**——只认标签会把后者判成「没有图」。
    裸行按「以 ``/`` 或 ``http`` 开头、或带图片后缀」识别，不把小说正文收进来。
    """
    raw = str(text or "")
    out: List[str] = list(_IMG_SRC_RE.findall(raw))
    for line in raw.splitlines():
        line = line.strip()
        if not line or "<" in line:
            continue
        if line.lower().startswith("http") or line.startswith(("/", "./")) \
                or _MEDIA_EXT[SHAPE_IMAGE].search(line):
            out.append(line)
    return out


def content_placeholder_reason(text: str, rule: str = "") -> str:
    """正文是否选中了「正在准备章节图片」占位容器（空串 = 不是占位）。

    这类页面把图片交给运行时 CMS 填充，静态 DOM 只有一个 placeholder；选择器语法上
    能选中它、引擎也会判非空，但阅读器里永远没有图。判据留在 quality，生成链/调试链
    共用，不在 stage_pipeline 各写一份。
    """
    body = str(text or "")
    markers = ("正在准备章节图片", "chapter-image-placeholder", "正在加载图片，请稍候")
    if not any(m in body for m in markers):
        return ""
    ru = str(rule or "").lower()
    if "chapter-images" in ru or "chapter_images" in ru:
        return "正文规则选中了章节图片占位容器（图片由页面脚本运行时填充）"
    return ""


def image_content_reason(text: str) -> str:
    """图片源正文**读没读到真图** → 原因（空串 = 没问题）。

    四档，读不到就是 **fail**（不是附注）：占位图 / 多条地址没拆开 /
    只有相对路径（缺图片主机）/ 完整地址不足 :data:`IMAGE_CONTENT_MIN`。

    **不看后缀**：733 漫画这类站的图片走自己的接口
    （``api.733.so/newfile.php?data=...``），地址里没有 ``.jpg``——
    按「完整地址」计数才不误杀它们。
    """
    urls = content_urls(text)
    lazy = _lazy_placeholder_reason(text)
    if lazy:
        return lazy
    blob_only = [u for u in urls if u.lower().startswith(("blob:", "data:"))]
    if blob_only and not [u for u in urls if u.lower().startswith(("http://", "https://"))]:
        return "正文只有浏览器临时图片地址（%s），App 无法加载" % blob_only[0][:60]
    placeholders = [u for u in urls if _PLACEHOLDER_IMG_RE.search(u)]
    if placeholders:
        return "正文只有占位图（%s），没有读到真实图片" % placeholders[0][:60]
    joined = [u for u in urls if _JOINED_URL_RE.search(u)]
    if joined:
        return "多张图片地址没有被拆开（%s）" % joined[0][:60]
    full = [u for u in urls if u.lower().startswith(("http://", "https://"))]
    if not full:
        relative = [u for u in urls if u.startswith(("/", "./"))]
        if relative:
            return "正文里只有相对路径图片，缺少图片主机（%s）" % relative[0][:60]
        return "正文里没有解析出任何图片地址"
    if len(full) < IMAGE_CONTENT_MIN:
        return "正文只有 %d 张完整图片地址，少于 %d 张" % (len(full), IMAGE_CONTENT_MIN)
    return ""

#: 错误页特征词。**仅当提取值总字符 < SHORT_CONTENT_CHARS 时启用**——
#: 整页含「登录」太常见（导航栏就有），长正文里出现「404」也可能是巧合
CONTENT_NOISE_MARKERS: List[str] = [
    "验证码",
    "人机验证",
    "安全验证",
    "访问验证",
    "安全检测",
    "继续访问",
    "页面不存在",
    "内容不存在",
    "章节不存在",
    "已下架",
    "正在审核",
    "维护中",
    "站点维护",
    "请开启JavaScript",
    "请开启javascript",
    "访问受限",
    "403 Forbidden",
    "Access Denied",
    "cloudflare",
    "captcha",
]


# ------------------------------------------------------------------ 数据结构


@dataclass
class Judgement:
    """一次判定的结论。``verdict`` 只有 pass / fail / unknown 三种。"""

    verdict: str
    reason: str = ""  # fail / unknown 的原因；pass 时为空
    shape: str = SHAPE_EMPTY  # 实测形态
    notes: List[str] = field(default_factory=list)  # 启发式附注，不改 verdict
    evidence: Dict[str, Any] = field(default_factory=dict)

    @property
    def has_notes(self) -> bool:
        return bool(self.notes)

    @property
    def ok(self) -> bool:
        """兼容映射：仅 fail → False。unknown 仍算 ok（不是坏，是测不了）。"""
        return self.verdict != VERDICT_FAIL

    @property
    def checker_state(self) -> Optional[bool]:
        """给 checker 的三态映射：pass→True / fail→False / unknown→None。

        沿用 checker「无法验证不给分、不误杀」的既有策略。
        """
        if self.verdict == VERDICT_PASS:
            return True
        if self.verdict == VERDICT_FAIL:
            return False
        return None

    def as_step_dict(
        self,
        name: str,
        url: str = "",
        page_id: str = "",
        values: Sequence[str] = (),
        matched_html: str = "",
        rule_error: str = "",
        detail: str = "",
    ) -> Dict[str, Any]:
        """摊平成 ``steps[]`` 的一项。

        **两个调用方必须共用这一个序列化口径。** 若「试跑」和「批量校验」
        各写一份摊平逻辑，一处忘记同步 verdict / notes 就会重新分叉——
        那正是本次改造要消灭的「同源不同判」。所以它放在这里，不放在
        verify.py 里。
        """
        return {
            # ---- 兼容字段：旧前端 / 快速生成 / AI 修复循环都读这两个 ----
            "name": name,
            "ok": self.ok,
            "detail": detail or self.reason or self.shape,
            # ---- 新字段 ----
            "verdict": self.verdict,
            "has_notes": self.has_notes,
            "notes": list(self.notes),
            "reason": self.reason,
            "shape": self.shape,
            "evidence": dict(self.evidence),
            "rule_error": rule_error,
            "url": url,
            "page_id": page_id,
            "values": list(values),
            "matched_html": matched_html,
        }


# ------------------------------------------------------------------ 形态嗅探


def _classify_value(text: str) -> str:
    """单条提取值属于哪种形态。扩展名与标签双通道，任一通道命中即归类。"""
    low = text.lower()
    for shape, pattern in _MEDIA_EXT.items():
        if pattern.search(low):
            return shape
    for shape, tag in _MEDIA_TAG.items():
        if tag in low:
            return shape
    return SHAPE_TEXT


def sniff_shape(values: Sequence[str]) -> Tuple[str, Dict[str, int]]:
    """实测形态嗅探。

    逐条分类后取占比最高者；最高占比未过半（≤ 0.5）→ mixed；全空 → empty。
    返回 (形态, 各形态计数)。
    """
    counts = {SHAPE_TEXT: 0, SHAPE_IMAGE: 0, SHAPE_AUDIO: 0}
    total = 0
    for raw in values or []:
        s = str(raw or "").strip()
        if not s:
            continue
        total += 1
        counts[_classify_value(s)] += 1
    if total == 0:
        return SHAPE_EMPTY, counts
    # 这里原本还有一条 `if hit == 0: return SHAPE_EMPTY`，**恒假、已删**：
    # `counts` 只有 text/image/audio 三个键，`_classify_value` 的返回值必属于其一；
    # 而上面 `total == 0` 已早退 ⇒ `sum(counts) == total ≥ 1` ⇒ `max ≥ 1`。
    # 将来若给 counts 加第四种形态，这条不变量要重新确认（别默认它还在）。
    shape, hit = max(counts.items(), key=lambda kv: kv[1])
    # 最高占比未过半即视为形态不统一：1:1 这类平局（如一条图片 + 一条文本）
    # 要判 mixed，所以用 <= 而非 <（plain < 会让平局落在 max() 的字典序赢家上）
    if hit / total <= 0.5:
        return SHAPE_MIXED, counts
    return shape, counts


# ------------------------------------------------------------------ 证据采集


def _tag_ratio(text: str) -> float:
    """提取值中 HTML 标签字符的占比（仅展示，不参与判定）。"""
    if not text:
        return 0.0
    tagged = sum(len(m.group(0)) for m in _TAG_RE.finditer(text))
    return round(tagged / len(text), 3)


def _noise_hit(text: str) -> str:
    """返回命中的第一个错误页特征词，未命中返回空串。"""
    for marker in CONTENT_NOISE_MARKERS:
        if marker in text:
            return marker
    return ""


def build_evidence(values: Sequence[str], matched_html: str = "") -> Dict[str, Any]:
    """构造结构化证据。``chars`` / ``cjk_chars`` 只作展示，**不参与判定**。"""
    clean = [str(v or "") for v in (values or [])]
    joined = "".join(clean)
    return {
        "values_total": len([v for v in clean if v.strip()]),
        "chars": len(joined),
        # 用 finditer 计数而不是 findall：findall 会为每个中文字符实体化一个
        # 字符串对象。150 万字符实测：峰值内存 findall 约 100MB、finditer 约 0MB。
        # 本改动针对的是**内存**，不是速度——耗时差异随机器与测法浮动
        # （同一段代码在不同机器上实测到过 1.0x 与 1.5x 两种结果），不要把它当性能优化引用。
        # 正文全文不截断，这个量级会真实出现，
        # 而这个字段只用于统计展示——不值得为它瞬时吃上百 MB
        "cjk_chars": sum(1 for _ in _CJK_RE.finditer(joined)),
        # 段落信息只能从命中节点的 HTML 拿：提取值那边换行早被折成空格了
        "block_seps": len(_BLOCK_SEP_RE.findall(matched_html or "")),
        "tag_ratio": _tag_ratio(joined),
        # 噪声词只在短内容上采信，避免长正文里的偶然命中污染证据
        "noise_hit": _noise_hit(joined) if len(joined) < SHORT_CONTENT_CHARS else "",
    }


# ------------------------------------------------------------------ 证据页面登记


def new_page(
    pages: Dict[str, Dict[str, Any]],
    page_id: str,
    url: str,
    html: str,
    status: int = 200,
    charset: str = "",
    fetched_at: str = "",
    cached: bool = False,
    origin: str = "",
) -> str:
    """把抓到的页面登记进 ``pages``（按 id 去重），返回实际可用的 page_id。

    原先这是 ``core/verify.py`` 的私有函数 ``_new_page``。提到这里是因为
    **「试跑」与「连 App 调试」两个调用方都要产出同形状的 ``pages[]``**，
    而 ``html`` 的截断口径（``MAX_PAGE_HTML_CHARS``）本来就定义在本模块——
    口径定义在这儿、实现却抄到第二个调用方去，正是本次改造反复在消灭的
    「同一件事写两处」。

    行为与原实现逐字一致，未做任何改动：
      - ``html`` 为空 → 返回 ``""``（不登记空页；调用方据此知道这步没有页面）
      - ``page_id`` 已存在 → 返回该 id，**保留先登记的那份**（搜索页与详情页
        可能是同一个 URL 但语义不同，先到先得）
      - ``truncated`` 按原始长度判定，``html`` 只存前 ``MAX_PAGE_HTML_CHARS`` 个字符
      - ``fetched_at`` / ``cached`` 由调用方从 ``fetch_ex()`` 的返回值透传，
        缺省是空串 / False（页面来源未知，不谎称它是刚抓的）
      - ``origin``：这份 HTML **是谁取回来的**——``"engine"``（本机引擎的调试链，
        App 手上那份：过了它的 JS / cookie / UA）或 ``"fetch"``（我们自己的
        ``fetch_ex`` 补抓，另一条 HTTP 栈）。界面上要标出来：两份**可能不是同一页**
        （L2–L4 的站点尤其），而「看源码改规则」正建立在这份材料上
    """
    if not html:
        return ""
    if page_id in pages:
        return page_id
    truncated = len(html) > MAX_PAGE_HTML_CHARS
    pages[page_id] = {
        "id": page_id,
        "url": url,
        "status": status,
        "charset": charset,
        # 页面缓存（core.fetch）命中时这两项说明「这份 HTML 是几分钟前抓的」。
        # 默认开着缓存，不标出来的话用户会把它当成刚抓的页面
        "fetched_at": fetched_at,
        "cached": cached,
        "html": html[:MAX_PAGE_HTML_CHARS],
        "len": len(html),
        "truncated": truncated,
        "origin": origin,
    }
    return page_id


def _shape_label(shape: str) -> str:
    return {
        SHAPE_TEXT: "文本",
        SHAPE_IMAGE: "图片",
        SHAPE_AUDIO: "音频",
        SHAPE_MIXED: "多种形态混合",
        SHAPE_EMPTY: "空",
    }.get(shape, shape)


def safe_int(value: Any, default: int = 0) -> int:
    """宽松取整。脏值（"" / [] / "abc" / None）一律降级为默认值。

    书源的 bookSourceType 是从外部 JSON 来的，历史上就出现过 ''/[]/字符串数字
    这类脏值。core/sanitize.py 的 int 字段清单只覆盖 concurrentRate /
    customOrder / respondTime / weight / lastUpdateTime，**不含 bookSourceType**，
    所以本函数是该字段的唯一防线。本模块是全部源的共用闸门：抛异常会中断整批
    校验，而降级为 0 最坏只是判定口径偏保守——按「不误杀」的立场，后者才对。

    OverflowError 也要接住：json.loads('{"bookSourceType": 1e400}') 会解析出
    inf，int(inf) 抛的正是 OverflowError，不接就会穿透这道闸门。
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


# ------------------------------------------------------------------ 材料判定


def entries_point_home(items: Any, site_url: str) -> bool:
    """这批条目是不是**把站点首页当成了详情页**（导航项被当成书/章节）。

    判据只有一条：条目里的链接等于站点根。**详情页不可能是站点根**——点进去回到
    首页，什么都不对。这条比「书名像不像书名」稳：那要词表，而这不需要。

    实测（2026-10-27 发发漫画）：容器写成导航栏 `.nav .a1` 时引擎照样 `verdict=pass`、
    `total=4`，而 `items[0]` 是 ``{"name": "首页", "book_url": "http://m.fafamh.com/"}``
    ——条数还比正确容器的 1 条多，任何「看条数」的判据都抓不住它。
    """
    from urllib.parse import urlsplit

    base = str(site_url or "").strip().rstrip("/")
    if not base or not isinstance(items, list):
        return False
    want = urlsplit(base)
    if not want.netloc:
        return False
    for row in items:
        if not isinstance(row, dict):
            continue
        for key in ("book_url", "chapter_url", "url"):
            got = str(row.get(key) or "").strip().rstrip("/")
            if not got:
                continue
            parts = urlsplit(got)
            if parts.netloc == want.netloc and parts.path in ("", "/"):
                return True
    return False


def _registrable_host(url: str) -> str:
    """注册域名的**粗粒度**取法（最后两段）：够区分 .com/.cc/.co 这类，不追求 PSL 精度。"""
    from urllib.parse import urlsplit

    host = (urlsplit(str(url or "")).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def chapters_off_site(chapters: Any, site_url: str) -> bool:
    """章节链接是不是**大多指向站外**（推荐位/友情链接，而不是本书目录）。

    判据只用「注册域名不同」：真章节通常在本站或本站同域，推荐位常链到别的站。
    实测 2026-11-08 包子：生成链的 toc 选中 `.recommend--item`，11 条全指
    `www.ttkan.co` 的小说，而源是 `cn.bzmanga.com`——引擎 ``verdict=pass``、
    条数也不少，只靠「非空」判不出来。
    """
    if not isinstance(chapters, list) or not chapters:
        return False
    want = _registrable_host(site_url)
    if not want:
        return False
    urls = [str(c.get("chapter_url") or c.get("url") or "")
            for c in chapters if isinstance(c, dict)]
    urls = [u for u in urls if u.lower().startswith(("http://", "https://"))]
    if not urls:
        return False
    off = sum(1 for u in urls if _registrable_host(u) != want)
    return off * 2 >= len(urls)


def chapters_are_book_siblings(chapters: Any, book_url: str) -> bool:
    """章节链接是不是与书页同级的其他书（推荐卡片），而不是本书章节。

    判据只有形状：绝对化后路径段数与书页相同、父路径也相同。真章节要么更深
    （/book/123/1.html），要么在另一条路径下（/chapter/123/456）。
    实测 2026-11-30 天天看：目录选中猜你喜欢，章节地址全是 /manhua/<别的书 id>。
    """
    from urllib.parse import urljoin, urlsplit

    if not isinstance(chapters, list) or not chapters or not str(book_url or "").strip():
        return False
    base = str(book_url)
    book_parts = [p for p in urlsplit(base).path.split("/") if p]
    if not book_parts:
        return False
    urls = [str(c.get("chapter_url") or c.get("url") or "").strip()
            for c in chapters if isinstance(c, dict)]
    urls = [u for u in urls if u]
    if not urls:
        return False
    for url in urls:
        parts = [p for p in urlsplit(urljoin(base, url)).path.split("/") if p]
        if len(parts) != len(book_parts) or parts[:-1] != book_parts[:-1]:
            return False
    return True


def interstitial_marker(html: str) -> str:
    """手里这份**不是站点本身、而是反爬拦截页**时，返回命中的那个词（否则空串）。

    用例：抽屉「整页源码」与生成链的材料都要先问这一句——按拦截页判层、按它写规则，
    出来的都是假结论（选得中、选中的不是站点），而界面上原本看不出这份材料是什么。

    **复用 `models.ANTI_BOT_MARKERS`，不另造词表**：一个页面「是不是反爬响应」只有一份判据
    （AGENTS #10）。实测两张真拦截页（2026-09-21）：`18read.net` 命中「安全验证」、
    `www.banxia.cc` 命中 `captcha`——现有词表就够，一个新词都不用加。

    **别拿「请稍候」这类通用词判**：实测小爱漫画的**正常**章节页正文里
    「正在加载图片，请稍候」出现 60 次——按它判会把正常页说成拦截页（与 `models.py`
    里那条「不要往词表里加裸 cloudflare」是同一类错）。

    另一种「不是站点」见 :func:`browser_error_marker`（浏览器自己的错误页）——两者的
    下一步动作不同，所以是两个判据、两个词表。
    """
    return anti_bot_marker_of(html)


#: Chromium 错误页（「无法访问此页面」）自己的标记：`main-frame-error` 是它那个容器的 id，
#: `neterror` 是它的样式/脚本命名空间。**不用文案判**——错误页文案随语言变（实测那份是
#: 「嗯… 无法访问此页面 / ERR_CONNECTION_CLOSED」），而这两个串不随语言变。
BROWSER_ERROR_MARKERS: List[str] = ["main-frame-error", "neterror"]


def browser_error_marker(html: str) -> str:
    """这份材料是**浏览器自己那张错误页**时返回命中的标记（否则空串）。

    为什么单独一个判据（而不是并进反爬词表）：**下一步动作完全不同**——反爬拦截页可以
    「给规则 + 带 webView，让 App 渲染时再过一次」，而错误页（连不上 / 被重置）连站点都没
    碰到，配什么规则都是错的。实测（2026-09-22）：`www.banxia.cc` 有一回引擎交回的是
    Edge 的错误页，**317642 字节、标题就是域名、一个反爬词都没有**——只按反爬词表判，
    它会被当成站点。
    """
    low = str(html or "").lower()
    for m in BROWSER_ERROR_MARKERS:
        if m in low:
            return m
    return ""


#: 真有密码输入框才算登录墙：正常页导航栏的「登录」二字太常见，所以只认结构、不认文案。
_PASSWORD_INPUT_RE = re.compile(r"""type\s*=\s*["']?\s*password""", re.I)


def blocked_material_reason(html: str) -> str:
    """这份材料是**拦截页 / 错误页 / 登录墙**吗 → 命中的原因（空串 = 不是）。

    **只要高精度确定性判据**：
    - 反爬词 ``interstitial_marker``（复用 `ANTI_BOT_MARKERS`）
    - 浏览器错误页 ``browser_error_marker``
    - 真有 ``type=password`` 密码框

    **不看 HTTP 状态码**：401/403/429 也常是「页面不存在」，单凭状态会把死页误标成
    「需验证」。状态码由调用方按需另用。
    """
    mark = interstitial_marker(html)
    if mark:
        return "反爬拦截页（%s）" % mark
    err = browser_error_marker(html)
    if err:
        return "浏览器错误页（%s）" % err
    if _PASSWORD_INPUT_RE.search(str(html or "")):
        return "登录墙（有密码输入框）"
    return ""


# ------------------------------------------------------------------ 正文判定


def short_content_note(chars: int) -> str:
    """「正文短得可疑」的那句话。**只描述，不改判定**（与附注同一纪律）。

    单独一个函数是为了让它**只有一份**：本地调试的报告（`_content_notes`）与
    JVM 结论的列表附注（`backend/api/sources.py`）都调它——两处各写一句就会漂，
    而漂的正是用户照着做判断的那句。阈值同理，只用 `SHORT_CONTENT_CHARS`。
    """
    return "正文较短（%d 字符），建议看一眼全文确认不是错误页" % chars


def _content_notes(
    source_type: int, shape: str, values: Sequence[str], evidence: Dict[str, Any]
) -> List[str]:
    """启发式附注。**只写 notes，绝不改 verdict。**"""
    notes: List[str] = []
    joined = "".join(str(v or "") for v in values)

    if STRUCT_TAG_RE.search(joined):
        notes.append(
            "提取值含结构性 HTML 标签（<div> 等），疑似选到容器而非正文；"
            "建议改用 @text，或加 ##<[^>]+>## 清洗"
        )

    if evidence.get("chars", 0) < SHORT_CONTENT_CHARS:
        notes.append(short_content_note(evidence.get("chars", 0)))
        hit = evidence.get("noise_hit") or ""
        if hit:
            notes.append("疑似错误页：命中「%s」" % hit)

    expected = EXPECTED_SHAPE.get(int(source_type or 0))
    if expected and shape not in (expected, SHAPE_EMPTY, SHAPE_MIXED):
        notes.append(
            "声明为%s，但提取结果像%s，建议核对 bookSourceType"
            % (
                BOOK_SOURCE_TYPE_NAMES.get(int(source_type or 0), source_type),
                _shape_label(shape),
            )
        )
    return notes


def judge_content(
    source_type: int,
    values: Sequence[str],
    rule: str,
    matched_html: str = "",
    rule_error: str = "",
) -> Judgement:
    """正文判定。前置分流顺序**不可调换**。"""
    st = safe_int(source_type)
    clean = [str(v or "") for v in (values or [])]
    shape, _counts = sniff_shape(clean)
    evidence = build_evidence(clean, matched_html)

    # 1) 下载源不解析正文。Legado 用 book.isWebFile 判定并跳过
    #    （Debug.kt:329-332、BookSourceCheckRepository.kt:221）；本项目无该字段，
    #    退化为按 bookSourceType == 3 判断
    if st == 3:
        return Judgement(VERDICT_UNKNOWN, "文件类书源，不解析正文", shape, [], evidence)

    # 2) 规则为空 —— Legado 不报错，而是把章节链接本身当正文返回
    #    （WebBook.kt:400-403），后果按类型不同
    if not str(rule or "").strip():
        if st == 0:
            return Judgement(
                VERDICT_FAIL,
                "正文规则为空；Legado 会把章节链接当作正文，无法阅读",
                shape,
                [],
                evidence,
            )
        if st in (1, 2):
            # **豁免不是验证**：图片/音频源回退用章节链接是 Legado 的正常行为
            # （WebBook.kt:400-403），但这次没有验证任何取值。与引擎那条链同一口径
            # （ValidateService.runContentStage 记 content_ok=null）——同一条事实
            # 两处各判一版，界面就分不清该信哪份（AGENTS #10）。
            return Judgement(
                VERDICT_UNKNOWN,
                "正文规则为空；Legado 回退为使用章节链接本身，未验证取值",
                shape,
                [],
                evidence,
            )
        return Judgement(
            VERDICT_UNKNOWN,
            "正文规则为空，且类型未知，无法判断是否符合预期",
            shape,
            [],
            evidence,
        )

    # 3) 规则回放不了 —— 是工具的能力边界，不是源坏了
    if str(rule_error or "").strip():
        return Judgement(VERDICT_UNKNOWN, str(rule_error), shape, [], evidence)

    # 4) 提取为空 —— 对应 Legado 的 ContentEmptyException（BookContent.kt:203-205）
    if evidence["values_total"] == 0:
        return Judgement(VERDICT_FAIL, "正文提取为空", shape, [], evidence)

    # 5) 图片源：正文非空**不等于**读到了真图。占位图（`pic_loading.gif`）、只有
    #    相对路径、多地址没拆开都能让引擎判 pass 而实际不可读——实测 2026-11-01
    #    发发漫画：生成链给出的规则取到 1 张占位图，整段照样 pass。
    #    **只对图片源生效**：文本源保持「非空即 pass」（Legado 只判 isBlank，
    #    本模块也不加长度阈值——见文件头与 test_nonempty_is_pass_even_if_very_short）。
    if st == 2:
        why = content_placeholder_reason("\n".join(clean), rule) or image_content_reason("\n".join(clean))
        if why:
            return Judgement(VERDICT_FAIL, why, shape, [], evidence)

    # 6) 非空即通过。附注不妨碍这一点
    return Judgement(
        VERDICT_PASS, "", shape, _content_notes(st, shape, clean, evidence), evidence
    )


# ------------------------------------------------------------------ 列表步骤判定


def judge_list_step(
    step: str,
    values: Sequence[str],
    matched_html: str = "",
    rule_error: str = "",
    source_type: int = 0,
    rule: str = "",
) -> Judgement:
    """目录 / 搜索结果列表判定（search / bookUrl / toc 三步共用）。

    ``rule`` 用来区分「规则为空」与「规则回放不了」——这两件事性质完全不同：
      - **规则为空**是**源的配置错误**（Legado 也解析不出东西）→ `fail`
      - **规则回放不了**是**我们的能力边界**（JS / 模板 / XPath）→ `unknown`

    压进同一个通道过（`_extract` 曾对空规则返回 ``"空规则"`` 哨兵），后果是
    `bookList` 为空的源被判成 unknown → `all_ok=True` → `core/repair/loop.py`
    把它当成「已经修好了」，AI 修复循环永远不会碰它。
    """
    # 入口归一化：只有精确等于 STEP_TOC 才启用 toc 语义，
    # 而调用方一个大写笔误（"TOC"）就会把本该 unknown 的结果变成 fail
    step_key = str(step or "").strip().lower()
    clean = [str(v or "") for v in (values or [])]
    shape, _counts = sniff_shape(clean)
    evidence = build_evidence(clean, matched_html)

    # 下载源不解析目录（Debug.kt:329-332）——豁免排在空规则判定之前
    if step_key == STEP_TOC and safe_int(source_type) == 3:
        return Judgement(VERDICT_UNKNOWN, "文件类书源不解析目录", shape, [], evidence)

    # 规则为空：与 judge_content 的空规则分支对称，同样是**源的配置错误**
    if not str(rule or "").strip():
        return Judgement(
            VERDICT_FAIL, "列表规则为空，Legado 无法解析", shape, [], evidence
        )

    # 规则回放不了：是工具的能力边界，不是源坏了
    if str(rule_error or "").strip():
        return Judgement(VERDICT_UNKNOWN, str(rule_error), shape, [], evidence)

    # 解析为空 —— 对应 TocEmptyException（BookSourceCheckRepository.kt:236）
    if evidence["values_total"] == 0:
        return Judgement(VERDICT_FAIL, "解析结果为空", shape, [], evidence)

    notes: List[str] = []
    if step_key == STEP_TOC and evidence["values_total"] < 3:
        notes.append("章节数偏少（%d），目录可能分页加载" % evidence["values_total"])
    return Judgement(VERDICT_PASS, "", shape, notes, evidence)


# ------------------------------------------------------------------ 静态错配检查

#: 可能是 URL 规则的字段（Legado 的 webView 是 URL 规则的选项，不是 ContentRule 字段）
#: **URL 规则**在书源里的位置：(容器键, 字段名)，容器键为空串表示在书源顶层。
#:
#: webView 是 **URL 规则**的选项（`AnalyzeUrl.kt:254` 的 `option.useWebView()`），
#: 所以「开没开」必须扫全这些位置——**少扫一处会得出相反的结论**，而错误提示
#: 比没有提示更糟：用户会照着去改一个本来没问题的源。
#:
#: `ruleToc.chapterUrl` 是 2026-09-16 补的：正文请求用的是**它**解析出来的章节 URL
#: （`WebBook.kt:429`），原来只扫前三个，于是库里 5 条源一直被误报「webJs 不生效」。
#:
#: `ruleContent.nextContentUrl` **不在此列**——它是取值规则
#: （`getStringList(..., isUrl = true)`，`BookContent.kt:257`），不携带 URL 选项。
#: 加之前先确认它到底是不是 URL 规则，别照着"看起来像 URL"往里塞。
_URL_RULE_PATHS = (
    ("", "searchUrl"),
    ("", "exploreUrl"),
    ("ruleBookInfo", "tocUrl"),
    ("ruleToc", "chapterUrl"),
)

_WEBVIEW_ON_RE = re.compile(r'"?webView"?\s*:\s*(?:true|"true"|1)', re.I)


def _any_url_rule_uses_webview(source: Dict[str, Any]) -> bool:
    """扫**所有** URL 规则，看有没有哪条开了 webView（形如 ``url,{"webView":true}``）。

    遍历 `_URL_RULE_PATHS` 而不是硬编码：少扫一处就是静默的**反向结论**。
    """
    src = source or {}
    for container, field in _URL_RULE_PATHS:
        holder = src if not container else (src.get(container) or {})
        if not isinstance(holder, dict):
            continue
        if _WEBVIEW_ON_RE.search(str(holder.get(field, "") or "")):
            return True
    return False


def static_misconfig_notes(source: Dict[str, Any]) -> List[str]:
    """书源级静态错配检查（与抓取结果无关）。

    这些错配**靠「看 HTML 源码」是发现不了的**，只有读 Legado 源码才知道：
      - ruleContent.webJs 非空，但 URL 规则未开 webView → webJs 不生效
        （AnalyzeUrl.kt:441 的 ``if (this.useWebView && useWebView)``，
         以及 :457,467 的 ``javaScript = webJs ?: jsStr``）
      - bookSourceType == 4 → Legado 无此取值
        （BookSourceType.kt:8-11 的 @IntDef 只有 0~3）
    """
    src = source or {}
    notes: List[str] = []

    content = src.get("ruleContent") or {}
    if str(content.get("webJs", "") or "").strip() and not _any_url_rule_uses_webview(
        src
    ):
        notes.append(
            "ruleContent.webJs 已配置，但 URL 规则未开启 webView，"
            "该段 JS 在 Legado 中不会生效（AnalyzeUrl.kt:441）"
        )

    if safe_int(src.get("bookSourceType", 0)) == 4:
        notes.append(
            "bookSourceType=4 是 Legado 不存在的取值，导出后行为未定义，建议改为 0~3"
        )

    return notes


def rate_interval_ms(value: Any) -> int:
    """``concurrentRate`` → 同一书源两次请求之间的最小间隔（毫秒）。0 = 不限速。

    这是源**自己声明**的限速，语义照 Legado（``ConcurrentRateLimiter.kt:82`` 的
    注释：「并发控制为 次数/毫秒，非并发实际为 1/毫秒」）：

      - ``"n/m"``：n 次 / m 毫秒 → 折算成每 m/n 毫秒一次
      - 纯数字 ``x``：1 次 / x 毫秒

    **关于 ``"n/m"`` 的近似**：App 是**窗口/突发**语义——n 次可以连着发完，再等到
    窗口满 m 毫秒。这里折算成**均匀间隔**，总速率一致但突发形状不同（我们不允许
    开头连发）。方向是**更严格**，防封上更安全，但这不是与 App 的精确等价，
    别当成"和 App 一样"来依赖。

    没声明、``"0"``、解析不了 → 一律 0（不限速）。方向同样是保守的：宁可多打几个
    请求，也不凭猜测给正常源插一个间隔把它拖慢。

    放在 quality 而不是 checker：checker（异步批量校验）与 fetch（同步抓取，
    试跑 / App 调试补抓 / 快速新增源都走它）都要用，而 fetch 不该反向依赖 checker
    （这个反向依赖的坑有前例）。判定与限速的口径全仓库只此一处。

    注意这个字段在 Legado 里是 String（``BaseSource.kt:35``），别按 int 解析——
    ``"1/2"`` 会被 int() 打回 0，那正是我们曾经在 sanitize 里犯过的错。
    """
    if value is None:
        return 0
    text = str(value).strip()
    if not text or text == "0":
        return 0
    if "/" in text:
        head, _, tail = text.partition("/")
        try:
            limit, interval = int(head), int(tail)
        except (TypeError, ValueError):
            return 0
        if limit <= 0 or interval <= 0:
            return 0
        return max(1, round(interval / limit))
    try:
        return max(0, int(float(text)))
    # OverflowError 必须接：`float("1e400")` 返回 inf 而**不报错**，到 `int(inf)`
    # 才抛——漏掉它的话，库里一条 `"1e400"` 脏数据就能让整批校验崩掉
    except (TypeError, ValueError, OverflowError):
        return 0


__all__ = [
    "Judgement",
    "VERDICT_PASS",
    "VERDICT_FAIL",
    "VERDICT_UNKNOWN",
    "SHAPE_TEXT",
    "SHAPE_IMAGE",
    "SHAPE_AUDIO",
    "SHAPE_MIXED",
    "SHAPE_EMPTY",
    "STEP_SEARCH",
    "STEP_BOOK_URL",
    "STEP_TOC",
    "sniff_shape",
    "build_evidence",
    "content_urls",
    "image_content_reason",
    "IMAGE_CONTENT_MIN",
    "judge_content",
    "judge_list_step",
    "static_misconfig_notes",
    "new_page",
    "rate_interval_ms",
    "EXPECTED_SHAPE",
    "STRUCT_TAG_RE",
    "CONTENT_NOISE_MARKERS",
    "MAX_PAGE_HTML_CHARS",
    "MAX_MATCHED_HTML_CHARS",
    "MATCHED_NODES_LIMIT",
    "MAX_EVIDENCE_TOTAL_CHARS",
    "SHORT_CONTENT_CHARS",
    "safe_int",
    "short_content_note",
    "interstitial_marker",
    "browser_error_marker",
    "BROWSER_ERROR_MARKERS",
]

#: 每段**必须产出**的那个下一步入口：`(结构化里的键, 没取到时的话)`。
#: 顺序即「链的前进方向」——搜索给详情页地址、详情给目录页地址、目录给正文页地址。
STAGE_ENTRY = {
    "search": ("items", "搜索段没有解析出书籍（items 为空）"),
    #: 详情段**不要求** `toc_url`：留空时 App 直接拿详情页当目录页（上游 `BookInfo`），
    #: 而很多站的章节列表就内嵌在详情页里（实测 2026-10-27 发发漫画：留空 → 目录段
    #: `total=233`；让 AI 猜一个「目录页链接」→ 抓到「下一章」地址 → 取到 0 章）。
    #: 详情段的产出交给**目录段**验——那一段拿不到章节才说明真需要独立 `tocUrl`。
    "bookUrl": ("name", "详情段没有取到书名（name 为空）"),
    "toc": ("chapter_list", "目录段没有解析出章节（chapter_list 为空）"),
}


def segment_usable(stage: str, result: Any, site_url: str = "",
                   source_type: Optional[int] = None,
                   rule: str = "", book_url: str = "") -> Tuple[bool, str]:
    """这一段**验收通过了吗**：返回 ``(通过, 原因)``。空串原因 = 通过。

    判据全是引擎侧的现成事实（``steps[].verdict`` 与 ``structured``），不另设一套：

      - ``verdict`` 必须是 ``pass``——``unknown``（规则为空 / 材料不够）不算通过；
      - 每段再要它该产出的那个入口（:data:`STAGE_ENTRY`）。**空列表不算通过**：
        规则可能对，但这页确实没结果，下一段无从开始；
      - 列表段的条目**不能全指向站点首页**（:func:`entries_point_home`）：容器选成
        导航栏时引擎照样 ``pass``，只是每条链接都回到首页；
      - **正文段**再要正文**真的可读**（``source_type`` 给了才启用）：
        引擎的 ``pass`` 只说明非空，占位图也一样 pass（实测 2026-11-01 发发漫画：
        生成链规则只取到 ``pic_loading.gif``，整段判成通过）。判据复用
        :func:`judge_content`，**不在这里另写一套形态判据**。

    放在这里而不是编排层：这是「这段结果可不可用」的判断，与 ``verdict`` 同族；
    一键生成只是它目前唯一的调用方。

    ``source_type`` / ``rule`` 是**可选**的：不给就退回旧行为（只判 ``verdict`` +
    ``STAGE_ENTRY``）——老调用方零影响，也让「正文形态」这一档的启用点显式可见。

    **语义类（关键词命中）不在这里当硬闸**：它只是搜索候选的证据
    （`backend.jobs.generate_source_job._entry_facts` 的 `keyword_hits`），
    因为模糊搜索会让命中率不成立——用它判死会把好源判坏（AGENTS #4）。
    """
    if not isinstance(result, dict):
        return False, "没有拿到调试结果"
    step = step_of(result, stage, {})
    if stage == "toc" and not book_url:
        book_items = (step_of(result, "bookUrl", {}).get("structured") or {}).get("items") or []
        for row in book_items:
            if isinstance(row, dict) and row.get("book_url"):
                book_url = str(row["book_url"])
                break
    verdict = str(step.get("verdict") or "")
    if verdict != "pass":
        return False, str(step.get("detail")
                          or "verdict=%s" % (verdict or "（没有这一步）"))
    structured = step.get("structured") or {}
    key, reason = STAGE_ENTRY.get(stage, ("", ""))
    if key and not structured.get(key):
        return False, reason
    if stage == "content" and source_type is not None:
        from core.app_debug import content_output

        # 正文全文的取法只有一份（`content_output` 认那条 `└` 记账行）：
        # 直接把 `step["values"]` 拼起来会把事件日志一起当正文算。
        text = content_output(step.get("values") or [])
        judged = judge_content(int(source_type or 0), [text], rule)
        if judged.verdict != VERDICT_PASS:
            return False, judged.reason or "正文不可读（%s）" % judged.verdict
    entries = (structured.get("items") or structured.get("chapters")
               or structured.get("chapter_list") or [])
    if site_url and entries_point_home(entries, site_url):
        return False, "解析出的条目指向站点首页——容器选到了导航栏，不是书/章节列表"
    chapters = structured.get("chapters") or structured.get("chapter_list")
    if stage == "toc" and chapters_are_book_siblings(chapters, book_url):
        return False, "章节链接全是与书页同级的其他书（推荐卡片），不是本书章节"
    if stage == "toc" and chapters_off_site(chapters, site_url):
        return False, "章节链接大多指向站外——容器选到了推荐位，不是本书目录"
    return True, ""
