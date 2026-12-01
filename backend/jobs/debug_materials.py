# -*- coding: utf-8 -*-
"""调试任务行 → 材料（**唯一一份**，端点和 AI 补全任务都从这里取）。

「材料在后端、前端只报引用」是同一条纪律：前端传 ``job_id + step``，谁需要材料谁
在这里取。API 层和任务体各抄一遍的后果不是报错，是两边对「哪一步、哪一页、缺材料
时说什么」的判断慢慢分开——那时界面上会同时出现两种说法。

失败一律给 HTTP 语义的 400/404（调用方是端点；任务体拿到的是同一个异常，`runner`
会把它记成任务失败原因）。**不静默返回空 HTML**：空材料必须能分辨出「没有任务」
「没有这一步」「这一步没抓到页面」（AGENTS #4）。
"""
from __future__ import annotations

import copy
import json
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from fastapi import HTTPException

from core.debug_result import page_map, page_of, step_of
from core.material import MATERIAL_RENDERED_DOM


class RenderOutcome(NamedTuple):
    """「按步渲染」的结果契约：状态、材料、原因、耗时。

    ``status``：
      - ``upgraded``  渲染成功，``material`` 可用；
      - ``already``   这一页本来就是渲染后的材料，不重跑；
      - ``not_needed``判据说这页不需要渲染；
      - ``skipped``   渲染不了（没地址 / 引擎失败 / 没成），``reason`` 必带。
    """

    status: str
    material: Optional[Dict[str, Any]] = None
    reason: str = ""
    cost_sec: float = 0.0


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


def job_source(job: Any) -> Dict[str, Any]:
    """任务行里的源 JSON（rule_try 的求值要用完整 BookSource）。"""
    payload = (job or {}).get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    source = (payload or {}).get("source") if isinstance(payload, dict) else None
    if not isinstance(source, dict) or not source:
        raise HTTPException(400, "任务里没有源 JSON")
    return source


def step_health(result: Any) -> Dict[str, str]:
    """**每步的材料体检**：``{步名: 码}``，码 ∈ ``ok`` / ``interstitial`` / ``browser_error``。

    为什么要有它：调试结果里四段的材料都在，而 AI 补全一次只看**当前段**
    （`debug_step_material` 按 step 取）。反爬往往只拦某一段（搜索页被拦、正文页正常），
    只看本段就回答不了「这个源到底哪一步没法写规则」。

    判据**复用** `core.quality` 的两个标记函数（一份判据，AGENTS #10）：
    拦截页与浏览器错误页的下一步动作不同，所以是两个码、不是一句笼统的「异常」。
    """
    from core.quality import browser_error_marker, interstitial_marker

    steps = (result or {}).get("steps") if isinstance(result, dict) else None
    by_id = page_map(result)
    out: Dict[str, str] = {}
    for step in (steps or []):
        if not isinstance(step, dict):
            continue
        name = str(step.get("name") or "")
        if not name or name in out:
            continue
        html = str((by_id.get(str(step.get("page_id") or "")) or {}).get("html") or "")
        if not html:
            continue                      # 没材料不判（读不到 ≠ 材料坏了）
        if interstitial_marker(html):
            out[name] = "interstitial"
        elif browser_error_marker(html):
            out[name] = "browser_error"
        else:
            out[name] = "ok"
    return out


def _step_page(job: Any, job_id: str, step_name: str) -> Tuple[Any, Any, Dict[str, Any]]:
    """`(step, page, result)`——「哪一步、拿哪一页」的判据**只在这里**。

    材料与层级（`debug_step_layer`）都要问这一份：两处各查一遍，同一段「按 step 找
    page」的逻辑会长出两份，漂起来是对同一步给出不同的页。
    """
    if not job:
        raise HTTPException(404, "没有这个任务：%s" % job_id)
    try:
        result = json.loads(job.get("result_json") or "{}")
    except ValueError:
        result = {}
    step = step_of(result, step_name)
    if not step:
        raise HTTPException(404, "任务 %s 的结果里没有 %s 步" % (job_id, step_name))
    return step, page_of(result, step), result


def debug_step_layer(job: Any, job_id: str, step_name: str) -> Dict[str, Any]:
    """这一步这一页的**层级**（`core.page_layer` 判的，`pages[].page_layer`）。

    取值类快验要读它：层是 L3/L4 时目标是运行时对象或接口给的，**静态材料里读不到**
    ——那种「取到空」不能当成「规则没选中」（实测 2026-10-28 发发漫画：正文页的目标
    由 JS 从 base64 负载里拼出来，DOM 里只有一张 pic_loading.gif）。
    """
    _step, page, _result = _step_page(job, job_id, step_name)
    layer = (page or {}).get("page_layer")
    return layer if isinstance(layer, dict) else {}


#: 引擎「拉浏览器」的单步超时（秒）：渲染升级与 webView 复核同一条物理链路——都要
#: 起浏览器、跑页面脚本、等数据回来。实测 2026-10-28 发发漫画正文页 50.4 秒。
BROWSER_STEP_TIMEOUT = 120


def upgraded_material(
    job: Any,
    job_id: str,
    step: str,
    *,
    timeout: int = BROWSER_STEP_TIMEOUT,
    cookie: str = "",
    proxy: str = "",
    run_dir: Any = None,
    runner: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """这一段判为「**先渲染**」时，用带 webView 的同一 URL 重跑一次，返回渲染后的材料。

    ``None`` = 没升级（材料本来就够读 / 没有页面地址 / 引擎那边没成），调用方按原样继续
    并**说清**——不假装成功（AGENTS #4）。

    为什么要有它：`core.page_layer` 说目标只在运行时/接口里时，这份材料里根本没有目标，
    快验只会给出「取不到」、模型只能猜。而**本地引擎本来就能渲染**——URL 规则带上
    `webView` 就会走 App 后台 WebView（本机是它的真浏览器 shadow），页面脚本真的跑一遍。
    实测同一页：渲染前 `#commicBox` 里是 `pic_loading.gif`，渲染后是 34 张真图，引擎取到
    的正文从 357 字符变成 2000 字符。**不连 App，也不换成我们自己的浏览器**：验收与执行
    同源，材料才对得上后面那次真跑。

    返回渲染后那一步的材料（形状与 :func:`debug_step_material` 一致，外加 `step_row` /
    `page` / `result` / `cost_sec`），调用方据此把材料换掉。
    """
    from core.debug_keys import render_key
    from core.jvm_debug import material_kind
    from core.page_layer import VERDICT_NEEDS_RENDER, material_verdict

    step_row, page, _old_result = _step_page(job, job_id, step)
    verdict = material_verdict((page or {}).get("page_layer"), material_kind(page))
    if verdict != VERDICT_NEEDS_RENDER:
        return None
    url = str((step_row or {}).get("url") or "")
    if not url:
        # 那一步没取到页面地址：渲染不了。**不是**「不需要渲染」——原因要说清，
        # 否则上游只会看到一次没有变化的材料，以为判据错了。
        return {"skipped": "这一步的结果里没有页面地址，渲染不了"}
    source = job_source(job)
    try:
        key = render_key(step, url)
    except ValueError as exc:
        return {"skipped": str(exc)}

    run = runner
    if run is None:
        from core import jvm_debug

        run = jvm_debug.run_jvm_debug
    # 渲染是**偶发**会失败的（浏览器导航本身会抖：实测 2026-10-29 同一次请求
    # `browser_error: chrome-error://chromewebdata/`，重跑两次都好）。所以试两次，
    # 仍不成才如实交回原因——一次抖动就把落点整段丢掉，是这次踩到的坑。
    attempts = 2
    last_why = ""
    for attempt in range(attempts):
        started = time.monotonic()
        try:
            got = run(source, key=key, timeout=int(timeout), cookie=str(cookie or ""),
                      proxy=engine_proxy(proxy, source=source),
                      run_dir=run_dir if attempt == 0 else None,
                      keep_run_dir=attempt == 0)
        except Exception as exc:  # 引擎/浏览器那边任何失败都不带走这次任务
            last_why = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            continue
        cost = round(time.monotonic() - started, 1)
        built, why = _upgraded_from(got, step, url, cost)
        if built is not None:
            return built
        last_why = why
    return {"skipped": last_why or "渲染没成，原因未记录"}


def _upgraded_from(got: Any, step: str, url: str, cost: float) -> Tuple[Optional[Dict[str, Any]], str]:
    """把渲染那一次的结果构造成材料 → ``(材料 or None, 没成的原因)``。

    失败原因要能分辨**渲染本身没成**（浏览器报错页 / 页面空 / 没走渲染）与
    **渲染成了但这一步没拿到**（key 形态不对之类）——两件事的下一步动作不同。
    """
    from core.jvm_debug import material_kind

    if not isinstance(got, dict):
        return None, "渲染那一次没有返回结果体"
    render_why = str(got.get("render_reason") or "")
    new_step = step_of(got, step)
    new_page = page_of(got, new_step)
    html = str((new_page or {}).get("html") or "")
    if not new_step or not html.strip():
        return None, ("渲染没成：%s" % render_why) if render_why else             "渲染成了，但这次结果里没有这一步的页面"
    # **渲染没成**由材料种类这一份判据说（`core.jvm_debug.material_kind`）：URL 选项没生效
    # 时引擎交回的仍是那份静态页，种类就不是 `rendered_dom`——消费侧不必自己推断
    # 「这次渲染了吗」，那正是「消费侧解释原料」。
    # **渲染完成 ≠ 数据填完**：侧车采「图片地址指纹」判的 `settled` 才是这一份材料
    # 能不能当内容看的判据。实测 2026-10-28 发发漫画正文页：一次渲染拿到 25 张图里
    # 22 张还是 `pic_loading.gif`，而两次张数都是 25——计数类判据看不出来。
    # `None`（老侧车没报）不许当成「稳定了」，也不许当成「不稳定」：如实标未知。
    kind = material_kind(new_page)
    if kind != MATERIAL_RENDERED_DOM:
        return None, "渲染没成：%s" % (render_why or "这一步的材料不是渲染出来的（%s）" % kind)
    settled = got.get("settled")
    return {
        "html": html,
        "base_url": str(new_step.get("url") or url),
        "result": got,
        "kind": kind,
        "settled": settled if isinstance(settled, bool) else None,
        "settle_samples": got.get("settle_samples"),
        "structured": new_step.get("structured")
        if isinstance(new_step.get("structured"), dict) else {},
        "runtime": new_step.get("runtime")
        if isinstance(new_step.get("runtime"), dict) else {},
        "step_row": new_step,
        "page": new_page,
        "cost_sec": cost,
    }, ""




def render_step(job: Any, job_id: str, stage: str, *,
                timeout: int = BROWSER_STEP_TIMEOUT, cookie: str = "", proxy: str = "",
                engine_dir: Any = None, run_dir: Any = None) -> RenderOutcome:
    """对**某一步**做一次渲染升级——AI 补全读材料时用（界面动作走调试链）。

    判据只有 `core.page_layer.material_verdict`（本函数不再做第二套判断）。
    成功返回 ``material``（形状同 `debug_step_material`）；失败 ``reason`` 必带原因
    （AGENTS #4）。**不修改任何规则**——渲染是观测。
    """
    from core.jvm_debug import material_kind
    from core.page_layer import VERDICT_NEEDS_RENDER, material_verdict

    _step_row, page, _result = _step_page(job, job_id, stage)
    if not page:
        return RenderOutcome("skipped", reason="这一步没有页面材料，渲染不了")
    kind = material_kind(page)
    if kind == MATERIAL_RENDERED_DOM:
        return RenderOutcome("already", reason="这一页已经是渲染后的材料")
    if material_verdict((page or {}).get("page_layer"), kind) != VERDICT_NEEDS_RENDER:
        return RenderOutcome("not_needed", reason="这一页不需要渲染")

    up = upgraded_material(job, job_id, stage, timeout=timeout, cookie=cookie,
                           proxy=proxy, run_dir=engine_dir)
    if not up or up.get("skipped"):
        why = str((up or {}).get("skipped") or "渲染没有返回材料")
        if run_dir is not None:
            from backend.jobs import run_events

            run_events.append_state(run_dir, "material", "skipped", stage=stage,
                                    reason=why[:200])
        return RenderOutcome("skipped", reason=why,
                             cost_sec=float((up or {}).get("cost_sec") or 0))
    if run_dir is not None:
        from backend.jobs import run_events

        run_events.append_state(run_dir, "material", "rendered", stage=stage,
                                cost_sec=up.get("cost_sec"), material_kind=up.get("kind"),
                                settled=up.get("settled"))
    return RenderOutcome("upgraded", material=up, cost_sec=float(up.get("cost_sec") or 0))


def engine_proxy(payload_proxy: Any = "", source: Any = None) -> str:
    """跑引擎用哪个代理。

    **按源判据**（`core.proxy_policy`）：显式载荷优先；否则只有这个源判成
    「需翻墙」**且**代理端口可连时才走代理。没有源信息时退回全局设置——
    手动调试那条路（连 App / 调试面板）没有群组可读，只能听全局。

    """
    from core.proxy_policy import proxy_for_source

    text = str(payload_proxy or "").strip()
    if text:
        return text
    if source is None:
        from core.settings_store import resolve_proxy

        return resolve_proxy()
    return proxy_for_source(source=source)


#: **复核要在哪一步跑、从哪儿看「产出的地址」**。判据是上游结构——产出地址的那一步
#: 不等于用地址的那一步：`chapterUrl` 在**目录步**逐章求值，`bookUrl` 在**搜索步**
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
    """复核那一次要跑的 ``(引擎 step, key, 原因)``。原因非空 = 跑不了。"""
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


def apply_webview(source: Dict[str, Any], step: str) -> Dict[str, Any]:
    """给「要渲染的那一步」的 URL 规则加上 `webView` 选项，返回**改后的源副本**。

    ``source`` 为 None = **没改成**，`reason` 说为什么（没有可挂的位置 / 那条规则是空的 /
    已经带过 / 形态不认识）。调用方据此**不动源**并如实报出——静默不改等于什么都没做。

    改法由规则的**现有形态**决定（判据与实现都在 `core.autofill.patch_url_rule`）：
    URL 字面量直接接选项、已带选项的并进那段 JSON、取值规则加一段行尾替换、已含 `##`
    的把选项并进现有 replacement。选择器那一段一律原样。
    """
    import copy

    from core.autofill import (patch_url_rule, rule_path_value, set_rule_path_value,
                               webview_rule_is_literal, webview_rule_path)

    path = webview_rule_path(source, step)
    if not path:
        return {"path": "", "source": None, "before": "", "after": "", "shape": "",
                "reason": "这一步的页面地址不是由它自己的 URL 规则产出的，没有可挂的位置"}
    before = rule_path_value(source, path)
    after, shape, why = patch_url_rule(before, literal=webview_rule_is_literal(step))
    if why:
        return {"path": path, "source": None, "before": before, "after": "",
                "shape": "", "reason": why}
    if shape == "already":
        return {"path": path, "source": None, "before": before, "after": after,
                "shape": "already", "reason": "这条规则已经带 webView 选项"}
    patched = copy.deepcopy(source)
    set_rule_path_value(patched, path, after)
    return {"path": path, "source": patched, "before": before, "after": after,
            "shape": shape, "reason": ""}


def apply_charset(source: Dict[str, Any], step: str = "search") -> Dict[str, Any]:
    """给产出该步地址的 URL 规则加 charset（当前只用于 searchUrl）。

    与 apply_webview 同一套返回形状；写法复用 core.urls.ensure_option（唯一序列化）。
    """
    import copy

    from core.autofill import rule_path_value, set_rule_path_value, webview_rule_path
    from core.urls import ensure_option

    path = webview_rule_path(source, step)
    if not path:
        return {"path": "", "source": None, "before": "", "after": "", "shape": "",
                "reason": "这一步没有可挂 charset 的 URL 规则"}
    before = rule_path_value(source, path)
    after, state, why = ensure_option(before, "charset", "UTF-8")
    if why:
        return {"path": path, "source": None, "before": before, "after": "",
                "shape": "", "reason": why}
    if state == "already":
        return {"path": path, "source": None, "before": before, "after": after,
                "shape": "already", "reason": "这条规则已经带 charset"}
    patched = copy.deepcopy(source)
    set_rule_path_value(patched, path, after)
    return {"path": path, "source": patched, "before": before, "after": after,
            "shape": state, "reason": ""}


def repair_search_encoding(source: Dict[str, Any], result: Any, *,
                           keyword: str = "", timeout: int = BROWSER_STEP_TIMEOUT,
                           cookie: str = "", proxy: str = "",
                           runner: Optional[Callable[..., Dict[str, Any]]] = None
                           ) -> Optional[WebViewOutcome]:
    """搜索页是编码跳转壳时，给 searchUrl 落 charset 并重跑搜索验证。

    只从**现有结果**读 navigation 事实，不额外抓页面；验证跑的是 search（产出地址那一步）。
    None = 不需要这项修复。
    """
    from core.debug_result import page_of, step_of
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
        source, "search", apply=lambda src: apply_charset(src, "search"), accept=accept,
        keyword=keyword, timeout=timeout, cookie=cookie, proxy=proxy, runner=runner)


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
) -> WebViewOutcome:
    """落一个 URL 选项 + 跑产出该地址的那一步 + 由调用方判产出是否可用。

    apply 负责改源（返回 apply_webview 同形状）；accept(got, run_step, step) 是这一
    选项的验收判据（webView 看产出地址里有没有该选项；charset 看搜索有没有条目）。
    复核跑的是产出地址的那一步，而不是用地址的那一步（理由见 apply_webview 注释）。
    """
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
    run_step, key, why = webview_verify_key(step, patched, keyword=keyword, toc_url=toc_url,
                                            explore_url=explore_url)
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
            last = WebViewOutcome(
                status="unverified", changed=False, path=path, shape=shape,
                scope=run_step, verdict=verdict,
                reason="复核那一次 %s 步没跑成，验不了：%s"
                       % (run_step, str(row.get("detail") or row.get("reason")
                                        or "verdict=%s" % verdict)[:160]))
            continue
        ok, accept_why = accept(got, run_step, step)
        if ok:
            return WebViewOutcome(
                status="applied", changed=True, path=path, before=str(out.get("before") or ""),
                after=str(out.get("after") or ""), shape=shape, source=patched,
                verdict=verdict, scope="produced-by-" + run_step, produced=True, result=got)
        return WebViewOutcome(
            status="rejected", changed=False, path=path, shape=shape, verdict=verdict,
            scope="produced-by-" + run_step, produced=False, reason=accept_why)
    return last


def _accept_webview(got: Dict[str, Any], run_step: str, step: str) -> Tuple[bool, str]:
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
    """webView 的落源/复核：apply_webview + verify_option（唯一落源实现）。"""
    return verify_option(
        source, step, apply=lambda src: apply_webview(src, step), accept=_accept_webview,
        keyword=keyword, toc_url=toc_url, explore_url=explore_url,
        timeout=timeout, cookie=cookie, proxy=proxy, runner=runner)


def verify_inputs(source: Dict[str, Any], result: Any, payload: Dict[str, Any],
                  *, fallback_keyword: str = "") -> Dict[str, str]:
    """复核那一次要用的三样：关键词、目录页地址、发现页地址。

    都从**同一个调试任务**里取——复核要按同一次的条件跑，否则那句「复核通过」可能是
    另一套条件下通过的。目录页地址是目录步的产出（`tocUrl` 为空时它等于详情页的产出），
    关键词是这一轮进入搜索那一步用的那个；**单步调试的任务行没有关键词**（key 就是
    那一步的 URL），这时用调用方带进来的 `fallback_keyword`（UI「调试选项」里此刻的
    关键词，随提交进任务 payload——没有它，正文/目录步的改动整链复核必被拒）。
    """
    steps = {str(s.get("name")): s for s in ((result or {}).get("steps") or [])
             if isinstance(s, dict)}
    key = str(payload.get("key") or "")
    return {
        # `key` 里带 `://` 说明这一轮是从某个地址起跑的，那不是关键词
        "keyword": ("" if "://" in key else key) or str(fallback_keyword or ""),
        "toc_url": str((steps.get("toc") or {}).get("url")
                       or (steps.get("bookUrl") or {}).get("url") or ""),
        "explore_url": str(source.get("exploreUrl") or ""),
    }


def debug_step_material(job: Any, job_id: str,
                        step_name: str) -> Tuple[str, str, Dict[str, Any], str,
                                                 Dict[str, Any], Dict[str, Any]]:
    """从任务行取一步的材料：``(html, base_url, result, kind, structured, runtime)``。

    ``kind`` 是**材料种类**（判据在 `core.jvm_debug.material_kind`，结果已判在
    `page["material_kind"]` 上）：`rendered_dom` / `webjs_output` / `static_html` /
    `unknown`（读不到渲染事实）。这份「整页」在页面脚本生效时其实是那段脚本的返回值
    （实测 27150 字节全是图片地址、没有任何标签）——消费方拿它解 HTML 会得到空结构，
    而**看起来像「这页没有结构」**。所以种类必须跟着材料一起交出去。

    ``structured`` / ``runtime`` 是这一步引擎侧的两份材料（没有就是空 dict）：消费方要的是
    **我们查出来的那一行**，不是自己再从 ``result`` 里找一遍——同一段「哪一步、拿哪个」
    的判据长两份，漂起来只会是两边对同一步给出不同结果。

    ``runtime`` 的 `globals` 是页面里候选数据源（全局对象/数组）的**形状**：正文的地址
    常常不在 DOM 里，而在某个全局变量上，而变量名不能猜（`params` 只是某个站点的叫法）。
    """
    step, page, result = _step_page(job, job_id, step_name)
    html = str((page or {}).get("html") or "")
    if not html.strip():
        raise HTTPException(400, "这一步没有页面材料，先跑一次完整调试")
    from core.jvm_debug import material_kind

    structured = step.get("structured") if isinstance(step.get("structured"), dict) else {}
    runtime = step.get("runtime") if isinstance(step.get("runtime"), dict) else {}
    return (html, str(step.get("url") or ""), result,
            material_kind(page), structured, runtime)
