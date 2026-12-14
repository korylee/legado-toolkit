# -*- coding: utf-8 -*-
"""引擎复核（唯一一份）：apply -> 跑失败/产出那一步 -> accept -> 只在引擎异常时重试。

**复核跑哪一步由调用方说清**：URL 选项挂的地址来自产出它的那一步（`webview_verify_key`）；
源级请求头要验的是**失败的那一步本身**（`failed_step_key`），否则正文被拦时拿目录页
的通过去顶，等于没验。两条口径都从这里出，别处不再拼 key。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from core.debug_result import page_of, step_of
from core.request_conditions import apply_request_options


class WebViewOutcome(NamedTuple):
    """webView 落源/复核的唯一结果契约：每条返回路径都有全部字段。"""

    status: str          # applied | already | rejected | skipped | unverified
    changed: bool
    path: str = ""
    before: str = ""
    after: str = ""
    shape: str = ""
    source: Optional[Dict[str, Any]] = None
    reason: str = ""
    verdict: str = ""
    scope: str = ""
    produced: bool = False
    result: Optional[Dict[str, Any]] = None

BROWSER_STEP_TIMEOUT = 120


def engine_proxy(payload_proxy: Any = "", source: Any = None) -> str:
    """跑引擎用哪个代理。

    **按源判据**（`core.proxy_policy`）：显式载荷优先；否则只有这个源判成
    「需翻墙」**且**代理端口可连时才走代理。没有源信息时退回全局设置——
    手动调试那条路（连 App / 调试面板）没有群组可读，只能听全局；但 `off`
    仍然是一律不走（代理策略优先于「听全局」）。

    """
    from core.proxy_policy import proxy_for_source

    text = str(payload_proxy or "").strip()
    if text:
        return text
    if source is None:
        from core.proxy_policy import proxy_mode
        from core.settings_store import resolve_proxy

        return "" if proxy_mode() == "off" else resolve_proxy()
    return proxy_for_source(source=source)


#: **URL 选项的复核要在哪一步跑、从哪儿看「产出的地址」**。判据是上游结构——产出地址的
#: 那一步不等于用地址的那一步：`chapterUrl` 在**目录步**逐章求值，`bookUrl` 在**搜索步**
#: 逐条求值，而 `searchUrl` / `exploreUrl` / `tocUrl` 就是那一步自己的地址。
#:
#: ``(跑哪一步, 从 structured 的哪个列表读, 读哪个键)``；后两项为空 = 读那一步的 ``url``。
_VERIFY_TARGET = {
    "search": ("search", "", ""),
    "explore": ("explore", "", ""),
    "bookUrl": ("search", "items", "book_url"),
    "toc": ("toc", "", ""),
    "content": ("toc", "chapters", "chapter_url"),
    # 引擎还没把「下一页地址」交出来（`StructuredResult` 里没有它）→ 复核无从下手，
    # 所以这条落点先不启用：**没闸的改动不进源**。
    "nextContent": ("", "", ""),
}


def webview_verify_key(step: str, source: Dict[str, Any], *, keyword: str = "",
                       toc_url: str = "", explore_url: str = "") -> Tuple[str, str, str]:
    """URL 选项的复核要跑的 ``(引擎 step, key, 原因)``。原因非空 = 跑不了。"""
    from core import request_context

    target = _VERIFY_TARGET.get(step)
    if not target or not target[0]:
        return "", "", ("引擎现在不产出这一步的地址，复核无从下手（先不自动落）"
                        if step == "nextContent" else "没有这一步的复核口径")
    run_step = target[0]
    try:
        if run_step in ("search", "explore"):
            # 搜索/发现步的调试 key 是「关键词 / 发现页 URL」，不是页面地址，没有
            # webView 选项可挂；保存后条件就是同一个 build_key 输入，不走渲染包装。
            from core.debug_keys import build_key

            if run_step == "explore" and not explore_url:
                explore_url = str((source or {}).get("exploreUrl") or "")
            return run_step, build_key(run_step, "", explore_url=explore_url,
                                       keyword=keyword), ""
        # toc（以及将来的 content/chapter 步）：这是页面地址，按「保存后条件」构造
        # （源里已带 webView 时用渲染形态，保证验收条件 == 保存条件）。
        ctx = request_context.effective_request(
            run_step, source, url=str(toc_url or ""), base_url=str(toc_url or ""),
            keyword=keyword, explore_url=explore_url)
        return run_step, ctx.key, ctx.error
    except ValueError as exc:
        return "", "", str(exc)


def failed_step_key(step: str, *, keyword: str = "", toc_url: str = "",
                    explore_url: str = "", book_url: str = "",
                    chapter_url: str = "") -> Tuple[str, str, str]:
    """**失败的那一步本身**要跑的 ``(引擎 step, key, 原因)``。原因非空 = 跑不了。

    源级请求头（Referer/Origin…）影响的是这一步的请求，不是产出地址的上一步：正文被
    防盗链拦了却拿目录页的「通过」当验收，是把一个没验过的改动写进源。
    """
    from core.debug_keys import build_key

    if step == "search":
        if not keyword:
            return "", "", "调试结果里没有关键词，无法复核搜索这一步"
        return "search", build_key("search", "", keyword=keyword), ""
    if step == "explore":
        if not explore_url:
            return "", "", "调试结果里没有发现页地址，无法复核发现这一步"
        return "explore", build_key("explore", "", explore_url=explore_url), ""
    if step == "toc":
        if not toc_url:
            return "", "", "调试结果里没有目录页地址，无法复核目录这一步"
        return "toc", build_key("toc", toc_url), ""
    if step == "bookUrl":
        if not book_url:
            return "", "", "调试结果里没有产出的详情页地址，无法复核详情这一步"
        return "bookUrl", build_key("info", book_url), ""
    if step == "content":
        if not chapter_url:
            return "", "", "调试结果里没有产出的章节地址，无法复核正文这一步"
        return "content", build_key("content", chapter_url), ""
    return "", "", "没有这一步的复核口径（引擎不产出它的地址）"


def _produced_addresses(step: str, row: Dict[str, Any]) -> List[str]:
    """复核那一步**产出的地址**（位置由 `_VERIFY_TARGET` 定，不在这里另判一遍）。"""
    _run, bag, field = _VERIFY_TARGET.get(step) or ("", "", "")
    if not bag:
        return [str(row.get("url") or "")]
    items = (row.get("structured") or {}).get(bag) or []
    return [str(it.get(field) or "") for it in items if isinstance(it, dict)]


def _has_webview_option(url: str) -> bool:
    """这个地址的选项里**解析得出** webView 吗。

    不看子串：`"webView" in url` 对三种失效全判通过——双选项（上游只取第一个 `,{`，
    我们加的那段被丢）、`##` 段数被吞、选项落在 URL 中间。解析才作数，而解析用全仓
    剥选项的那一份实现（`core.urls.RuleCarrier.parse(..., strict=False)`）。
    """
    from core.urls import RuleCarrier

    _carrier = RuleCarrier.parse(url, strict=False)
    _bare, opts = _carrier.selector, _carrier.options
    return bool(opts.get("webView"))


def repair_search_encoding(source: Dict[str, Any], result: Any, *,
                           keyword: str = "", timeout: int = BROWSER_STEP_TIMEOUT,
                           cookie: str = "", proxy: str = "",
                           runner: Optional[Callable[..., Dict[str, Any]]] = None
                           ) -> Optional[WebViewOutcome]:
    """搜索页是编码跳转壳时，给 searchUrl 落 charset 并重跑搜索验证。

    只从**现有结果**读 navigation 事实，不额外抓页面；验证跑的是 search（产出地址那一步）。
    None = 不需要这项修复。
    """
    from core.quality import segment_usable

    page = page_of(result, step_of(result, "search", {}))
    nav = ((page or {}).get("page_layer") or {}).get("navigation")
    if not isinstance(nav, dict) or not nav.get("needs_url_encoding"):
        return None
    site_url = str(source.get("bookSourceUrl") or "")
    source_type = int(source.get("bookSourceType") or 0)

    def accept(got: Dict[str, Any], _run_step: str, _step: str) -> Tuple[bool, str]:
        return segment_usable("search", got, site_url, source_type=source_type)

    return verify_option(
        source, "search",
        apply=lambda src: apply_request_options(src, "search", {"charset": "UTF-8"}),
        accept=accept, keyword=keyword, timeout=timeout, cookie=cookie,
        proxy=proxy, runner=runner)


def verify_option(
    source: Dict[str, Any],
    step: str,
    *,
    apply: Callable[[Dict[str, Any]], Dict[str, Any]],
    accept: Callable[[Dict[str, Any], str, str], Tuple[bool, str]],
    keyword: str = "",
    toc_url: str = "",
    explore_url: str = "",
    timeout: int = BROWSER_STEP_TIMEOUT,
    cookie: str = "",
    proxy: str = "",
    runner: Optional[Callable[..., Dict[str, Any]]] = None,
    run_target: Optional[Tuple[str, str]] = None,
) -> WebViewOutcome:
    """落一个选项 + 跑 ``run_target``（缺省是产出该地址的那一步）+ 由调用方判产出。

    apply 负责改源（返回 apply_request_options 同形状）；accept(got, run_step, step) 是这一
    选项的验收判据。URL 选项跑产出地址的那一步（理由见 apply_request_options 注释）；
    源级请求头传 `run_target=failed_step_key(step, ...)`，验的是失败的那一步。
    每个候选只在**引擎异常/传输层失败**时重试一次；一页稳定的 verdict=fail 是结论。
    """
    from core.proxy_policy import transport_failure

    out = apply(source)
    path = str(out.get("path") or "")
    shape = str(out.get("shape") or "")
    if not out.get("source"):
        if shape == "already":
            return WebViewOutcome(status="already", changed=False, path=path, shape=shape,
                                  source=source, reason=str(out.get("reason") or ""))
        return WebViewOutcome(status="rejected", changed=False, path=path, shape=shape,
                              reason=str(out.get("reason") or "没有可挂的位置"))
    patched = out["source"]
    if run_target is None:
        run_step, key, why = webview_verify_key(
            step, patched, keyword=keyword, toc_url=toc_url, explore_url=explore_url)
    else:
        run_step, key = run_target
        why = "" if (run_step and key) else "没有可跑的复核目标"
    if why:
        return WebViewOutcome(status="rejected", changed=False, path=path, shape=shape,
                              reason=why)
    run = runner
    if run is None:
        from core import jvm_debug

        run = jvm_debug.run_jvm_debug
    last = WebViewOutcome(status="unverified", changed=False, path=path, shape=shape,
                          scope=run_step, reason="复核没跑成")
    for _attempt in range(2):
        try:
            got = run(patched, key=key, timeout=int(timeout), cookie=str(cookie or ""),
                      proxy=engine_proxy(proxy, source=source),
                      run_dir=None, keep_run_dir=False)
        except Exception as exc:
            last = WebViewOutcome(status="unverified", changed=False, path=path, shape=shape,
                                  scope=run_step,
                                  reason="复核那一次没跑成：%s: %s"
                                         % (type(exc).__name__, str(exc)[:160]))
            continue
        if not isinstance(got, dict):
            last = WebViewOutcome(status="unverified", changed=False, path=path, shape=shape,
                                  scope=run_step, reason="复核那一次没有返回结果体")
            continue
        row = step_of(got, run_step)
        if not row:
            last = WebViewOutcome(status="unverified", changed=False, path=path, shape=shape,
                                  scope=run_step,
                                  reason="复核结果里没有 %s 这一步" % run_step)
            continue
        verdict = str(row.get("verdict") or "")
        if verdict != "pass":
            detail = str(row.get("detail") or row.get("reason")
                         or "verdict=%s" % verdict)
            last = WebViewOutcome(
                status="unverified", changed=False, path=path, shape=shape,
                scope=run_step, verdict=verdict,
                reason="复核那一次 %s 步没跑成，验不了：%s" % (run_step, detail[:160]))
            if transport_failure(detail):
                continue          # 网络层抖动：再给一次机会
            return last           # 稳定的失败是结论，重跑只会得到同一页
        ok, accept_why = accept(got, run_step, step)
        # URL 选项验的是「产出该地址的那一步」；源级请求头验的是失败的那一步本身。
        scope = ("ran-" + run_step) if run_target is not None else ("produced-by-" + run_step)
        if ok:
            return WebViewOutcome(
                status="applied", changed=True, path=path, before=str(out.get("before") or ""),
                after=str(out.get("after") or ""), shape=shape, source=patched,
                verdict=verdict, scope=scope, produced=True, result=got)
        return WebViewOutcome(
            status="rejected", changed=False, path=path, shape=shape, verdict=verdict,
            scope=scope, produced=False, reason=accept_why)
    return last


def accept_webview(got: Dict[str, Any], run_step: str, step: str) -> Tuple[bool, str]:
    """webView 的验收：跑成的那一步产出的地址里解析得出 webView。"""
    row = step_of(got, run_step)
    addresses = _produced_addresses(step, row)
    if any(_has_webview_option(u) for u in addresses):
        return True, ""
    return False, ("%s 步跑成了，但它产出的 %d 条地址里解析不出 webView 选项"
                   "——规则被改坏、选项被上游吞掉，或选项落在了地址中间"
                   % (run_step, len(addresses)))


def verify_webview(
    source: Dict[str, Any],
    step: str,
    *,
    keyword: str = "",
    toc_url: str = "",
    explore_url: str = "",
    timeout: int = BROWSER_STEP_TIMEOUT,
    cookie: str = "",
    proxy: str = "",
    runner: Optional[Callable[..., Dict[str, Any]]] = None,
) -> WebViewOutcome:
    """webView 的落源/复核：apply_request_options + verify_option（唯一落源实现）。"""
    return verify_option(
        source, step,
        apply=lambda src: apply_request_options(src, step, {"webView": True}),
        accept=accept_webview, keyword=keyword, toc_url=toc_url,
        explore_url=explore_url, timeout=timeout, cookie=cookie, proxy=proxy,
        runner=runner)


def verify_inputs(source: Dict[str, Any], result: Any, payload: Dict[str, Any],
                  *, fallback_keyword: str = "") -> Dict[str, str]:
    """复核要用的上下文：关键词、目录页地址、发现页地址、产出的详情/章节地址。

    都从**同一个调试任务**里取——复核要按同一次的条件跑，否则那句「复核通过」可能是
    另一套条件下通过的。目录页地址是目录步的产出（`tocUrl` 为空时它等于详情页的产出），
    关键词是这一轮进入搜索那一步用的那个；**单步调试的任务行没有关键词**（key 就是
    那一步的 URL），这时用调用方带进来的 `fallback_keyword`（UI「调试选项」里此刻的
    关键词，随提交进任务 payload——没有它，正文/目录步的改动整链复核必被拒）。
    详情页/章节地址只用于「验失败的那一步」（`failed_step_key`）：
    正文被拦时不能拿目录页的通过去顶。
    """
    steps = {str(s.get("name")): s for s in ((result or {}).get("steps") or [])
             if isinstance(s, dict)}
    key = str(payload.get("key") or "")
    # 全链调试：产出地址在前一步的结构化结果里；单步调试（从详情/章节 URL 起跑）：
    # 那一步自己的 `url` 就是这次要重跑的地址——两条都指向「失败的那一页」。
    book_from_search = next((u for u in _produced_addresses(
        "bookUrl", steps.get("search") or {}) if u), "")
    book_url = book_from_search or str((steps.get("bookUrl") or {}).get("url") or "")
    chapter_from_toc = next((u for u in _produced_addresses(
        "content", steps.get("toc") or {}) if u), "")
    chapter_url = chapter_from_toc or str((steps.get("content") or {}).get("url") or "")
    return {
        # `key` 里带 `://` 说明这一轮是从某个地址起跑的，那不是关键词
        "keyword": ("" if "://" in key else key) or str(fallback_keyword or ""),
        "toc_url": str((steps.get("toc") or {}).get("url")
                       or (steps.get("bookUrl") or {}).get("url") or ""),
        "explore_url": str(source.get("exploreUrl") or ""),
        "book_url": book_url,
        "chapter_url": chapter_url,
    }
