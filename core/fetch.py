# -*- coding: utf-8 -*-
"""由 services/add_source.py 拆分而来。"""

import ast
import collections
import gzip
import json
import hashlib
import threading
import time
import zlib
from typing import Any, Dict, Optional, Tuple

from core.constants import *
from core.quality import rate_interval_ms

# ------------------------------------------------------------------ 限速
# 源可以声明 concurrentRate（就是「这么打我你会被封」）。它是对**站点**的承诺，不因
# 我们这边是不是批量而变：本模块是全链路试跑、调试补抓页面、生成源的共同出口，
# 漏了它就是在连打——而失效源里混着「其实可修」的站，连打容易把能修的打成真封。
#
# 模块级状态 + 锁：fetch 是同步函数，调用方可能在 worker 线程里跑（生成任务走
# asyncio.to_thread），锁不能省。
_rate_last: Dict[str, float] = {}
_rate_lock = threading.Lock()


def _throttle(key: str, interval_ms: int) -> None:
    """等距上次同 key 请求满 ``interval_ms`` 毫秒再返回。"""
    if not key or interval_ms <= 0:
        return
    with _rate_lock:
        now = time.monotonic() * 1000.0
        last = _rate_last.get(key)
        wait_ms = 0.0 if last is None else max(0.0, interval_ms - (now - last))
        # 先占位再睡：别的线程读到的是「已排到的时刻」，不会有两个请求同时被放出去。
        # 锁也不能握进 sleep —— 那样一个慢源的等待会把所有源一起卡住
        _rate_last[key] = now + wait_ms
    if wait_ms > 0:
        time.sleep(wait_ms / 1000.0)


def _rate_key(source) -> Tuple[str, int]:
    """书源 dict → ``(限速键, 间隔毫秒)``。不传 source / 没声明限速 → ``("", 0)``。

    键用书的**导入原文 URL**：App 的 ``ConcurrentRateLimiter`` 也是按
    ``source.getKey()`` 记的（``ConcurrentRateLimiter.kt:64``）。别用规范化后的
    URL 当键——``strip().rstrip("/").lower()`` 会把两个不同的源合成一个。
    """
    if not isinstance(source, dict):
        return "", 0
    interval = rate_interval_ms(source.get("concurrentRate"))
    if interval <= 0:
        return "", 0
    return str(source.get("bookSourceUrl", "") or "").strip(), interval


def header_text(raw: Any) -> str:
    """``header`` 的规范文本：strip + 去 BOM（JSON / 换行 / JS 判定共用这一个入口）。

    BOM 必须先去：否则首字符不是 ``{``，会被当成行式头解析出一堆垃圾真的发出去。
    先 strip 再剥 BOM（BOM 前常带空格），源码里用转义写法——裸 BOM 零宽不可见，
    编辑一次就可能变成 ``lstrip("\ufeff")`` 而静默失效。
    """
    if not isinstance(raw, str):
        return ""
    return raw.strip().lstrip("\ufeff").strip()


def header_is_script(raw: Any) -> bool:
    """``header`` 是不是 JS 脚本（``@js:`` / ``<js>``）：那种形态只能由 App 执行。"""
    text = header_text(raw)
    return "<js" in text or "@js:" in text


def parse_source_header(raw: Any) -> tuple:
    """解析 Legado 书源的 ``header`` 字段，返回 ``(请求头, 不可用原因)``。

    Legado 支持两种写法：
      - JSON：``{"User-Agent":"...","Referer":"..."}``
      - 换行分隔：``User-Agent: xxx\\nReferer: yyy``

    已解析好的 dict（草稿对象里直接存了对象）按同一份请求头表读取：解析只有这一处，
    `request_context.header_map` 与 `merge_header_text` 都走它。

    含 JS（``<js`` / ``@js:``）时返回空头 + 原因。Legado 在 App 里有 Rhino 引擎
    可以执行（BaseSource.kt:102-124），我们离线做不到，所以只能标注为附注，
    **不因此判源失败**。

    本函数对脏值必须绝对宽容：``header`` 字段来自外部 JSON，任何输入都不得抛异常
    （该字段会被整批书源共用，抛异常会中断整批任务）。
    """
    # 脏值防御：``header`` 来自外部 JSON，可能是 None / 数字 / 列表 / 对象等非字符串。
    # 统一在此拦下，绝不让 .strip() 抛出 AttributeError / TypeError
    # （该字段被整批书源共用，抛异常会中断整批任务）。
    if raw is None:
        return {}, ""
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if v is not None}, ""
    if not isinstance(raw, str):
        return {}, "header 不是字符串，已忽略"

    text = header_text(raw)
    if not text:
        return {}, ""
    if header_is_script(raw):
        return {}, "header 含 JS 规则，需要 Legado 引擎，离线无法应用"

    # JSON 写法：看起来像 JSON（无论是否对象）就交给 json.loads 判，
    # 解析失败要给原因，不能静默丢。
    # 注意 `null` / `true` / `false` 是合法 JSON 字面量，但首字符既不特殊也不是
    # 数字——漏掉它们会被当换行写法处理，语义错位（例如 `null` 既非对象也无原因，
    # 变成静默空头）。别删这个子条件。
    if (
        text[:1] in ("{", "[", '"', "-")
        or text[:1].isdigit()
        or text in ("null", "true", "false")
    ):
        try:
            obj = json.loads(text)
        except Exception:
            # 与 App 的宽松 Gson 对齐：单引号键/值（库里 113 条 header 是这种写法）也要读。
            try:
                obj = ast.literal_eval(text)
            except Exception:
                return {}, "header 的 JSON 解析失败"
        if isinstance(obj, dict):
            return {str(k): str(v) for k, v in obj.items() if v is not None}, ""
        return {}, "header 的 JSON 不是对象"

    # 换行分隔写法
    headers = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, _sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key and value:
            headers[key] = value
    return headers, ""


def merge_header_text(raw: Any, extra: Dict[str, str]) -> Tuple[str, str]:
    """把所需请求头并进源 header 文本；返回 (合并后的 JSON, 不可合并原因)。

    **解析只有这一份**（本模块 parse_source_header）：JSON/换行/BOM/JS 的边界都在这。
    源 header 是 @js:/<js> 或解析失败时返回原因，调用方不得覆盖脚本。
    """
    base, why = parse_source_header(raw)
    if why:
        return "", why
    merged = {**base, **{str(k): str(v) for k, v in (extra or {}).items()}}
    return json.dumps(merged, ensure_ascii=False), ""


# ------------------------------------------------------------------ 页面缓存
# 「改一次选择器试一次」的反馈环原来是**重新联网**：实测单页 p50 805ms、一条链
# （搜索/详情/正文）2.4 秒上下，而**解析本身是毫秒级**。缓存只加在本模块唯一的
# 同步抓取出口上，所以 analyzer / 本机调试的补抓 / 快速新增源这几条链路**自动**受益，
# 不必逐个改。
#
# **与「结论缓存」是两件事**，名字与量级都必须分得开，否则会让人以为调了它就能
# 少校验：
#   本模块   **页面**：进程内、30 分钟、不落盘，与源是否已保存无关
#   checker  **结论**：落盘、14 / 7 / 1 天，按 fingerprint + probe_depth 比有效性
#: 页面去重的时间窗（秒）。一次批量校验常要跑几十分钟，同一个站的页在任务中途
#: 被重复抓是最该省下的请求——所以给足 30 分钟（等于「一次运行内基本不过期」），
#: 又不至于让一份页面在半天之后还当新页用。**只是一个常量**：不需要「任务内不过期」
#: 那种全局开关，也就没有并发任务互相覆盖纪元的问题。
PAGE_CACHE_TTL = 1800  # 秒
PAGE_CACHE_MAX_PAGES = 200  # 按页数计的 LRU 上限
#: 单页上限。**超出的不缓存**（理由见 `_cache_put`）。
#: 原来 1MB——正文页把 200 章拼起来很常见，超过就**每次都重抓**，恰是最耗时的
#: 那几页。这是「缓存」这条路停掉之后仍要修的一处：它只是去重，不是策略。
PAGE_CACHE_MAX_BYTES = 8 * 1024 * 1024
#: 一个页面至少该有这么大。**低于它就当「没抓到页面」**（不是「没搜到结果」）——
#: 实测反爬站回的是 2 字节的 `CN`；判据与理由见 `_too_small_to_be_a_page`。
MIN_PAGE_BYTES = 200

#: ``fetch_ex`` 的返回。``cached`` 为真表示这份来自缓存，``fetched_at`` 是它
#: **实际被抓到**的时刻（命中缓存时不是现在）——页面证据要据此标出「你看到的
#: 不是我刚抓的」。这是去重唯一需要露出来的线索。
Fetched = collections.namedtuple("Fetched", "html cached fetched_at")


_page_cache: "collections.OrderedDict" = collections.OrderedDict()
#: fetch 是同步函数，修复循环里会被多个线程同时调用（同文件头的「限速」一节）
_page_cache_lock = threading.RLock()
def _now_str() -> str:
    """缓存记录用的时间戳。格式与 ``core.store.now()`` 一致（都是给人看的），
    但**不 import store**——fetch 是抓取层，不该为一行时间格式把 SQLite 拖进来。"""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _charset_key(charset: Any) -> str:
    """charset 进缓存键的形态。它和 header 同源（来自书源 JSON），可能是脏值：
    非字符串一律当「没传」——下面的解码分支本来也只认字符串，两处口径必须一致，
    否则会出现「键相同、行为不同」。"""
    return charset.strip().lower() if isinstance(charset, str) else ""


def _cache_key(
    url: str,
    headers: dict,
    charset: Any,
    proxy: str,
    method: str = "GET",
    body: str = "",
) -> str:
    """缓存键 = **请求身份**（URL + 请求头 + charset + 代理 + 方法 + body）。

    只按 URL 做键会把两种身份的内容串在一起（同一类坑）：带登录态
    与不带登录态的源、换过 UA 的源，抓回来的不是同一份页面。代理也进键——换了
    出口 IP，同一个 URL 可能给出另一个地区的页面。method/body 同理：同 URL 的
    GET 与 POST（或不同 body）是两个请求，混用键会静默给出另一份响应——
    AGENTS #5b 的教训：影响结论的请求维度进键，而不是靠 TTL 掩盖。

    用哈希而不是把身份本身当键：URL 与请求头都可能很长，而键会常驻 200 份。
    ``url`` 传的是**编码后**的那份（见下面的 quote）：`?q=我` 与 `?q=%E6%88%91`
    是同一个请求，不该各占一格。
    """
    ident = "\x00".join(
        [
            url,
            "\x01".join(
                "%s=%s" % (str(k).lower(), v) for k, v in sorted(headers.items())
            ),
            _charset_key(charset),
            str(proxy or "").strip(),
            method.upper(),
            body,
        ]
    )
    return hashlib.sha1(ident.encode("utf-8")).hexdigest()


def _cache_get(key: str):
    with _page_cache_lock:
        item = _page_cache.get(key)
        if item is None:
            return None
        html, stamp, at = item
        if time.time() - at > PAGE_CACHE_TTL:
            del _page_cache[key]  # 过期即删：TTL 一到就必须回源，留着只占内存
            return None
        _page_cache.move_to_end(key)
        return html, stamp


def _cache_put(key: str, html: str, stamp: str) -> None:
    # **超上限的页面不缓存**，而不是截断后缓存：命中缓存必须与重新抓取**等价**。
    # 截断会让解析看到半页 HTML——同一个源两次试跑给出不同判定，而界面上没有任何
    # 东西说明为什么。宁可这一页每次都重抓（代价只是它一直显示「本次新抓」）。
    if len(html) > PAGE_CACHE_MAX_BYTES:
        return
    with _page_cache_lock:
        _page_cache[key] = (html, stamp, time.time())
        _page_cache.move_to_end(key)
        while len(_page_cache) > PAGE_CACHE_MAX_PAGES:
            _page_cache.popitem(last=False)  # LRU：最久没用过的先走


def page_cache_clear() -> None:
    """清空页面缓存。测试要它——模块级状态会跨用例串味（同 ``_rate_last``）。"""
    with _page_cache_lock:
        _page_cache.clear()


def page_cache_size() -> int:
    with _page_cache_lock:
        return len(_page_cache)


def fetch(
    url: str,
    timeout: int = 15,
    headers: dict = None,
    charset: str = "",
    proxy: str = "",
    source: Optional[Dict[str, Any]] = None,
) -> str:
    """抓取页面 HTML——``fetch_ex`` 的薄包装，只把 HTML 本身交出去。

    **缓存默认生效**（``CACHE_AUTO``）：同一份请求 5 分钟内不会再联网。需要知道
    「这份是刚抓的还是缓存里的」时用 ``fetch_ex``。
    """
    return fetch_ex(url, timeout, headers, charset, proxy, source).html


def _decompress(raw: bytes, resp: Any) -> bytes:
    """按响应头解压（gzip / deflate）——**不解压的后果是乱码，不是报错**。

    实测（2026-09-21）：某站的 CDN 对**没带** `Accept-Encoding` 的请求也回 gzip 变体
    （`X-Cache-Status: HIT`），于是抽屉「整页源码」一屏 U+FFFD，而同一页的「提取结果」
    是好的（那条走 App 引擎，OkHttp 自动解压）——两个页签对不上，读起来却像源的毛病。

    两条边界：
      - **头里没写、但字节以 gzip 魔数开头**也解：防的是回压缩变体却不说的站点
      - **解不开且字节确实是 gzip** 时**抛**（调用方各自的「抓取失败」路径接得住，
        见 `core.debug_steps.fetch_debug_pages` 与 `services/add_source` 的抓取口）；
        头里写了 gzip 但发的是普通正文（服务器配置错）按原样返回——那种情况退回
        原文比报失败有用
    """
    enc = ""
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            enc = str(headers.get("Content-Encoding", "") or "").strip().lower()
        except Exception:
            enc = ""
    looks_gzip = raw[:2] == b"\x1f\x8b"
    if not enc and looks_gzip:
        enc = "gzip"
    try:
        if enc in ("gzip", "x-gzip"):
            return gzip.decompress(raw)
        if enc == "deflate":
            try:
                return zlib.decompress(raw)
            except zlib.error:
                # 裸 deflate（不带 zlib 头）也是一种合法发法：负 wbits 再来一次
                return zlib.decompress(raw, -zlib.MAX_WBITS)
    except Exception as e:
        if looks_gzip:
            raise ValueError(
                "正文是 gzip 压缩的但解不开（Content-Encoding=%r）：%s" % (enc, e)
            )
        return raw
    return raw


def fetch_ex(
    url: str,
    timeout: int = 15,
    headers: dict = None,
    charset: str = "",
    proxy: str = "",
    source: Optional[Dict[str, Any]] = None,
    method: str = "GET",
    body: str = "",
) -> Fetched:
    """抓取页面，返回 ``Fetched(html, cached, fetched_at)``。

    与 Legado 的 ``AnalyzeUrl`` 对齐的部分：
      - ``headers``：书源自身的 header；缺 User-Agent 时补默认 UA
        （对齐 BaseSource.kt 缺 UA 补 UA 的行为）
      - ``charset``：优先用它解码，失败按常见编码回退
      - ``method``/``body``：URL 选项里的请求形态（``url,{"method":"POST",...}``），
        只有 GET / POST 两种（与 ``AnalyzeUrl`` 的 UrlOption 同口径）。GET 时
        ``body`` 忽略；POST 且 header 里没有 Content-Type 时补
        ``application/x-www-form-urlencoded``（对齐 AnalyzeUrl.kt:278——仅当
        body 不是 JSON / XML 时，那两种 App 也各按字面 Content-Type 发）
      - ``proxy``：形如 ``http://host:port``；留空走直连。
        **只支持 http 代理**——urllib 的 ProxyHandler 不认 ``socks5://``
        （会抛 ``unknown url type: socks5``）。**别处已经全部对齐**（CLI 帮助、README、
        `settings_store._PROXY_SCHEMES` 都只认 http/https）；这里只作复述，不要新增说法。
      - ``source``：完整的书源 dict。传了才会遵守它自己声明的 ``concurrentRate``
        限速（见文件头的「限速」一节）。**调用方应当传**——不传不会报错，只是
        那条链路不受限速约束，而这是静默的。

    **去重是默认行为、不是选项**：同一份请求在 ``PAGE_CACHE_TTL`` 内不再联网
    （``PAGE_CACHE_TTL``）。它**只缓存抓成功的**——失败页
    缓存下来会让「站点恢复了」看不见（urllib 对 4xx/5xx 直接抛，走不到写入那一步）。
    """
    method = str(method or "GET").strip().upper()
    if method not in ("GET", "POST"):
        # 显式拒绝而不是当 GET 发：调用方以为发的是 PUT，实际是 GET，
        # 这种「安静地做了另一件事」比报错难查得多
        raise ValueError("不支持的请求方法：%r（只能 GET / POST）" % method)
    body = str(body or "")
    if method == "GET":
        body = ""  # GET 不带 body（与 App 一致：选项里 body 仅 POST 生效）

    h = {
        "User-Agent": DEFAULT_UA,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        # 与浏览器 / OkHttp 一样要 gzip：**不是可选优化**——站点回压缩正文时，
        # 不解压拿到的是 gzip 字节被当文本强解的一屏乱码（urllib 认
        # `Content-Encoding` 但**不替我们解**），而它看起来像「源的内容就这样」。
        # 要了就得自己解，见 `_decompress`
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        # 值为空（含纯空白）的键不覆盖默认值。用 if v 挡不住 " "，而 urllib 发送前
        # 会 strip，结果服务端收到空 UA —— 与换行写法（已 strip）行为不一致。
        # None 单独挡：str(None) 是 "None"，会被当成真值把默认 UA 覆盖成字面量 "None"
        h.update(
            {
                str(k): str(v)
                for k, v in headers.items()
                if v is not None and str(v).strip()
            }
        )
    if method == "POST" and body and not any(k.lower() == "content-type" for k in h):
        low = body.lstrip()[:1]
        if low not in ("{", "<"):
            # 对齐 AnalyzeUrl.kt:278：表单类 body 不声明 Content-Type 时补默认；
            # JSON / XML 开头的 body App 不补（按调用方声明发），这里同样不补
            h["Content-Type"] = "application/x-www-form-urlencoded"

    # URL 里可能是**未编码的非 ASCII**（实测：引擎给出的搜索 URL 就是
    # `...?q=我` 这种原样形态），而 urllib 发送前会按 ascii 编码 → 抛
    # `'ascii' codec can't encode character`。必须在这里补一次编码。
    #
    # safe 保留全部 URL 结构字符**以及 `%`**：这样已经编码好的 `%E6%88%91`
    # 不会被二次编码成 `%25E6...`，对纯 ASCII 的 URL 完全幂等。
    url = urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")

    key = _cache_key(url, h, charset, proxy, method, body)
    # 去重查询放在**限速之前**：命中缓存根本没发请求，不该占掉一个限速名额
    # （否则「快了」的收益会被源自己声明的间隔吃掉大半）
    hit = _cache_get(key)
    if hit is not None:
        return Fetched(hit[0], True, hit[1])

    # 遵守源自己声明的限速。紧挨着真正的网络调用放，别提到函数开头——
    # 那样参数校验失败也会白白占掉一个限速名额
    _throttle(*_rate_key(source))

    # body 按 UTF-8 发：Legado 侧 url 选项的 body 也是字符串按请求 charset 编码，
    # 这里没把 charset 选项铺进来——响应解码已有 utf-8 → gbk → gb2312 回退，
    # 覆盖常见情况；真要按声明解码需要把它一路铺到这里，收益与改动面不成比例。
    data = body.encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(url, data=data, headers=h, method=method)

    # 代理：checker 一直支持 proxy，verify 之前不支持——这会让需要代理的源
    # 在试跑里表现为「连接失败」，被用户误判成源坏了
    opener = None
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        opener = urllib.request.build_opener(handler)

    open_fn = opener.open if opener is not None else urllib.request.urlopen
    with open_fn(req, timeout=timeout) as resp:
        raw = _decompress(resp.read(), resp)

    # charset 优先，其次按常见编码回退
    order = []
    # charset 与 header 同源（都取自书源 JSON），同样可能是脏值：
    # 直接 .strip() 会让 charset=123 抛 AttributeError。试跑接线后会直接从
    # source.get("charset") 传进来，所以这里必须挡
    if isinstance(charset, str) and charset.strip():
        order.append(charset.strip().lower())
    order += ["utf-8", "gbk", "gb2312", "big5"]
    html = ""
    for enc in order:
        try:
            html = raw.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        html = raw.decode("utf-8", errors="replace")

    stamp = _now_str()
    # 回填缓存（CACHE_REFRESH 也走这里——它正是「重抓并把新的写回去」）。
    # 走到这一行说明请求已经成功：4xx/5xx 由 urllib 抛异常，不会到这里
    _cache_put(key, html, stamp)
    return Fetched(html, False, stamp)


def extract_keyword(url: str) -> str:
    """从搜索 URL 中解出真实关键词（优先 q/keyboard 等常见参数）。"""
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parsed.query)
    for key in (
        "q",
        "keyboard",
        "key",
        "search",
        "keyword",
        "wd",
        "kw",
        "searchkey",
        "searchword",
        "query",
        "title",
        "s",
    ):
        if key in query and query[key][0].strip():
            return query[key][0].strip()
    return ""


def _placeholder_first_param(url: str) -> str:
    """关键词解不出来时，把 query 里的**第一个参数值**换成 `{{key}}`。

    搜索页的第一个 query 参数几乎总是关键词（`?searchString=x`、`?wd=…`）——这比
    维护一张参数名词表更省，而且词表本来就不全（`searchString` 就不在里面）。
    没有 query 就原样返回，让调用方看到「推不出来」而不是一个坏模板。
    """
    parts = urllib.parse.urlsplit(url)
    if not parts.query:
        return url
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not pairs:
        return url
    name = pairs[0][0]
    # 手工拼：`urlencode` 会把 `{}` 转义成 `%7B%7Bkey%7D%7D`，而 App 只认原样的 `{{key}}`
    rest = "&".join("%s=%s" % (urllib.parse.quote(k, safe=""),
                               urllib.parse.quote(v, safe="")) for k, v in pairs[1:])
    query = "%s={{key}}" % urllib.parse.quote(name, safe="")
    return urllib.parse.urlunsplit(parts._replace(query=query + ("&" + rest if rest else "")))


def make_search_url_template(url: str, keyword: str) -> str:
    """把真实关键词替换为 {{key}} 占位符，得到 searchUrl 模板。

    兼容 URL 中关键词为 URL 编码（%E7%BB%8D%E5%AE%8B）或明文（绍宋）两种形态。

    **空关键词必须早退**：`"".replace("", "{{key}}")` 会在**每个字符间隙**插一个
    占位符，产出 `{{key}}h{{key}}t{{key}}t{{key}}p…` 这种垃圾（实测 2026-10-27
    `?searchString=x`：参数名不在常见词表里 → 关键词解不出 → 模板被搅碎）。
    """
    if not str(keyword or "").strip():
        return _placeholder_first_param(url)
    template = url
    # 只替换 **query 部分**，而且只替换**参数值**：整串 `replace` 会把短关键词
    # 在别处的偶然出现也换掉——实测 `?wd=a&page=2` 时 `page` 被换成 `p{{key}}ge`
    # （关键词 `a`）。参数值是关键词出现位置的唯一合理范围。
    parts = urllib.parse.urlsplit(url)
    for candidate in (
        urllib.parse.quote(keyword, safe=""),
        urllib.parse.quote(keyword),
        keyword,
    ):
        if not candidate or candidate not in parts.query:
            continue
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if not any(v == urllib.parse.unquote(candidate) for _, v in pairs):
            continue
        replaced = [(k, "{{key}}" if urllib.parse.unquote(v) == urllib.parse.unquote(candidate) else v)
                    for k, v in pairs]
        rest = "&".join("%s=%s" % (urllib.parse.quote(k, safe=""),
                                   urllib.parse.quote(v, safe=""))
                        for k, v in replaced)
        template = urllib.parse.urlunsplit(parts._replace(query=rest))
        template = template.replace("%7B%7Bkey%7D%7D", "{{key}}")
        break
    # 若 q= 后没替换成功，用正则兜底
    if "{{key}}" not in template:
        template = re.sub(
            r"([?&](?:q|key|search|keyword|wd|kw|searchkey)=)[^&#]*",
            r"\1{{key}}",
            template,
        )
    return template


def _too_small_to_be_a_page(html: str) -> bool:
    """这份材料小得**不可能是一个页面**（不是「没搜到结果」，是「压根没抓到页面」）。

    判据只有一条长度下界，理由：实测两个极端都出现过——反爬站回的是 **2 字节的 `CN`**
    （`18read.net`），浏览器错误页则是 **317KB**（那个靠 `interstitial_marker` /
    `isBrowserError` 判，不是这里）。这里管的是**下界这一侧**。

    为什么值得单独一道闸门：`if html:` 这种判据会把 2 字节的 `CN` 当成「拿到了页面」，
    于是下游把「机器过不去那道验证」读成「站点不能搜」——**产出是一条静默的空源**
    （AGENTS #4）。它比 `_page_has_search_results` 更靠前：那条问的是
    「这份页面里有没有结果」，它问的是「这算不算一份页面」。
    """
    text = html or ""
    if re.search(r"<(?:html|head|body)\b", text, re.I):
        # 短的、结构完整的“无结果页”仍然是页面，不应因长度闸门被误送去
        # 引擎；真正需要兜底的是 `CN` 这类没有文档结构的响应。
        return False
    return len(text.encode("utf-8")) < MIN_PAGE_BYTES


def _page_has_search_results(html: str, keyword: str) -> bool:
    """这一份页面里**有没有这本书的搜索结果**（判据只有一份：`core.analyzer`）。

    为什么改成委托：这里原来自己写了一套「详情页链接正则 + 页面含关键词」的启发式，
    与 `analyze_search_page`（真正要拿这份页面去推规则的那份判据）**判的不是同一件事**。
    实测（2026-10-08，`m.qudushu.org/modules/article/search.php?q=我`）：抓回来就是结果页
    （10883 字节、50 个 `class="sone"` 条目、书名在页面上），而那条正则只认
    `/novel|book|detail|read|comic|manga|manhua|info|show|chapter` 这类路径词，
    这个站的详情链接是 `/html/1287420/asc-1/` → 判否 → `run_add` **静默降级成「仅发现」**，
    生成一条 `ruleSearch` 全空的源且 rc=0（AGENTS #4：用户看不到任何原因）。
    同一份页面的引擎跑出来是 `◇书籍总数:50`。

    两声号仍然留在前面：**空结果标记**（`EMPTY_RESULT_MARKERS`，如「没有搜索到」）与
    **关键词压根不在页面上**（这时无论什么信号都不该判成「搜到了这本书」）。
    """
    if not html or len(html) < 300:
        return False
    if any(m in html for m in EMPTY_RESULT_MARKERS):
        return False
    if keyword and keyword not in html:
        return False
    from core.analyzer import analyze_search_page

    try:
        return bool(analyze_search_page(html, keyword or "").get("results"))
    except Exception:
        # **判据读不出来时弃权（判否），不猜**：这一层问的是「有没有这本书的结果」，
        # 读不出来就没有证据说「有」。调用方据此走「未直接命中 → 探测/仅发现」那条
        # 既有路径，而不是被一条猜出来的 True 骗着落一份假源（AGENTS #4 反方向同一条）。
        # 已知的真实原因只有「传进来的不是字符串」（`fetch()` 恒返回字符串，调用方
        # 都是它）；片段输入曾经也会炸，那已在 `core.analyzer` 里修掉。
        return False


def probe_search_endpoint(domain: str, keyword: str, timeout: int = 12) -> tuple:
    """
    探测站点常见搜索端点，返回第一个能搜到结果 (url_template, found_url, param_name)。

    返回 (template_url, 实际命中URL, 参数名)；全部失败返回 (None, None, None)。
    """
    from urllib.parse import quote

    base = f"https://{domain}"
    kw_encoded = quote(keyword, safe="")
    attempts = 0
    for tmpl in SEARCH_ENDPOINT_TEMPLATES:
        for param in COMMON_PARAM_NAMES:
            if attempts >= PROBE_MAX_ATTEMPTS:
                return None, None, None
            attempts += 1
            url = base + tmpl.format(p=param, kw=kw_encoded)
            try:
                html = fetch(url, timeout=timeout)
            except Exception:
                continue
            if not _page_has_search_results(html, keyword):
                continue
            template = base + tmpl.format(p=param, kw="{{key}}")
            return template, url, param
    return None, None, None
