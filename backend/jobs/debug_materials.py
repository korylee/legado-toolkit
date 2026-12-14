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

import json
import time
from typing import Any, Callable, Dict, NamedTuple, Optional, Tuple

from fastapi import HTTPException

from core.debug_result import page_map, page_of, step_of
from core.material import MATERIAL_RENDERED_DOM
from backend.jobs.engine_verify import BROWSER_STEP_TIMEOUT, engine_proxy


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
