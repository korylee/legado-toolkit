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
from core.material import MATERIAL_RENDERED_DOM, MATERIAL_WEBJS_OUTPUT
from backend.jobs.engine_verify import BROWSER_STEP_TIMEOUT, engine_proxy


class RenderOutcome(NamedTuple):
    """「按步渲染」的结果契约：状态、材料、原因、耗时。

    ``status``：
      - ``upgraded``  渲染成功，``material`` 可用；
      - ``already``   这一页本来就是渲染后的材料，不重跑；
      - ``skipped``   渲染不了（没页面 / 被拦截 / 没地址 / 已有材料 / 引擎失败），
        ``reason`` 必带。
    """

    status: str
    material: Optional[Dict[str, Any]] = None
    reason: str = ""
    cost_sec: float = 0.0


#: 侧车给出的「页面未安静」原因 → 给用户看的一句话
_SETTLE_REASON_TEXT = {
    "mutation": "DOM 还在变化",
    "resource": "还有资源请求在完成",
    "loading": "页面还没加载完",
    "state_error": "稳定状态读不出来",
    "state_missing": "页面切换后稳定状态丢了",
    "install_error": "稳定观测装不上",
}


def unsettled_note(reason: str = "", idle_ms: Any = None) -> str:
    """「渲染未稳定」给人看的原因：带最后变化类目与已静止时长。"""
    code = str(reason or "")
    label = _SETTLE_REASON_TEXT.get(code, code or "原因未记录")
    if isinstance(idle_ms, (int, float)) and not isinstance(idle_ms, bool):
        return ("渲染后页面未稳定（最后一次变化：%s，已静止 %.1f 秒），"
                "交回的是填充中的快照" % (label, max(0.0, float(idle_ms)) / 1000.0))
    return "渲染后页面未稳定（%s），交回的是填充中的快照" % label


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


def find_step_page(job: Any, step_name: str) -> Optional[Tuple[Any, Any, Dict[str, Any]]]:
    """任务行 → ``(step, page, result)``；任务/结果/该步不存在返回 ``None``（纯查询，不抛）。"""
    if not job:
        return None
    try:
        result = json.loads(job.get("result_json") or "{}")
    except ValueError:
        result = {}
    step = step_of(result, step_name)
    if not step:
        return None
    return step, page_of(result, step), result


def _step_page(job: Any, job_id: str, step_name: str) -> Tuple[Any, Any, Dict[str, Any]]:
    """`(step, page, result)`——「哪一步、拿哪一页」的判据**只在这里**。

    材料与层级（`debug_step_layer`）都要问这一份：两处各查一遍，同一段「按 step 找
    page」的逻辑会长出两份，漂起来是对同一步给出不同的页。
    """
    if not job:
        raise HTTPException(404, "没有这个任务：%s" % job_id)
    found = find_step_page(job, step_name)
    if found is None:
        raise HTTPException(404, "任务 %s 的结果里没有 %s 步" % (job_id, step_name))
    return found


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


def render_eligibility(step_row: Any, page: Any) -> Tuple[str, str]:
    """这一段能不能做渲染探测 → ``(状态, 原因)``：空状态 = 可以探测。"""
    from core.quality import blocked_material_reason

    if not isinstance(page, dict) or not page:
        return "skipped", "这一步没有页面材料，渲染不了"
    html = str(page.get("html") or "")
    if html.strip():
        blocked = blocked_material_reason(html)
        if blocked:
            return "skipped", "材料被拦住了，渲染也拿不到站点数据：%s" % str(blocked)[:120]
    from core.jvm_debug import material_kind

    kind = material_kind(page)
    if kind in (MATERIAL_RENDERED_DOM, MATERIAL_WEBJS_OUTPUT) or page.get("rendered") is True:
        return "already", "这一页已经是渲染后的材料"
    if not str((step_row or {}).get("url") or "").strip():
        return "skipped", "这一步的结果里没有页面地址，渲染不了"
    return "", ""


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
) -> Dict[str, Any]:
    """用带 `webView` 的同一地址重跑一次，返回渲染后的材料。

    **失败驱动**：调用方在静态材料没产出可用阶段结果后才调它；这里只判机械条件
    （页面存在、未被拦截、有地址、尚未渲染），不再拿 `material_verdict` 预判要不要渲染。
    每次只跑**一次**——渲染探测每段最多一次，不在这里重试。

    返回渲染后的材料；不可渲染时返回 ``{"skipped": 原因, "cost_sec": 0}``，已渲染时
    返回 ``{"already": 原因, "cost_sec": 0}``。失败原因必须说清（AGENTS #4）。
    """
    from core.debug_keys import render_key

    step_row, page, _old_result = _step_page(job, job_id, step)
    status, why = render_eligibility(step_row, page)
    if status == "already":
        return {"already": why, "cost_sec": 0.0}
    if status == "skipped":
        return {"skipped": why, "cost_sec": 0.0}
    url = str((step_row or {}).get("url") or "")
    source = job_source(job)
    try:
        key = render_key(step, url)
    except ValueError as exc:
        return {"skipped": str(exc), "cost_sec": 0.0}

    run = runner
    if run is None:
        from core import jvm_debug

        run = jvm_debug.run_jvm_debug
    started = time.monotonic()
    try:
        got = run(source, key=key, timeout=int(timeout), cookie=str(cookie or ""),
                  proxy=engine_proxy(proxy, source=source),
                  run_dir=run_dir, keep_run_dir=True)
    except Exception as exc:  # 引擎/浏览器那边任何失败都不带走这次任务
        return {"skipped": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                "cost_sec": round(time.monotonic() - started, 1)}
    cost = round(time.monotonic() - started, 1)
    built, why = _upgraded_from(got, step, url, cost)
    if built is not None:
        return built
    return {"skipped": why or "渲染没成，原因未记录", "cost_sec": cost}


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
    # **渲染完成 ≠ 页面安静**：侧车判的 `settled` 才是这一份材料能不能当内容看的判据。
    # `None`（老侧车没报）不许当成「稳定了」，也不许当成「不稳定」：如实标未知。
    kind = material_kind(new_page)
    if kind != MATERIAL_RENDERED_DOM:
        return None, "渲染没成：%s" % (render_why or "这一步的材料不是渲染出来的（%s）" % kind)
    settled = got.get("settled")
    idle = got.get("settle_idle_ms")
    return {
        "html": html,
        "base_url": str(new_step.get("url") or url),
        "result": got,
        "kind": kind,
        "settled": settled if isinstance(settled, bool) else None,
        "settle_samples": got.get("settle_samples"),
        "settle_reason": str(got.get("settle_reason") or ""),
        "settle_idle_ms": int(idle) if isinstance(idle, int) and not isinstance(idle, bool) else None,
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
    """对**某一步**做一次失败驱动的渲染探测（生产路径在 `stage_pipeline.probe_render`）。

    搜索段按关键词起跑、不能用页面地址渲染；其余段只在静态材料没有产出可用阶段结果
    后才调用。事件明确记录 ``rendered`` / ``unsettled`` / ``skipped`` 与耗时。
    **不修改任何规则**——渲染是观测。
    """
    def _event(to: str, **data: Any) -> None:
        if run_dir is not None:
            from backend.jobs import run_events

            run_events.append_state(run_dir, "material", to, stage=stage, **data)

    if stage == "search":
        why = "搜索段按关键词起跑，不能按页面地址渲染"
        _event("skipped", reason=why, cost_sec=0.0)
        return RenderOutcome("skipped", reason=why)

    try:
        _step_row, page, _result = _step_page(job, job_id, stage)
    except HTTPException as exc:
        why = str(exc.detail)
        _event("skipped", reason=why[:200], cost_sec=0.0)
        return RenderOutcome("skipped", reason=why)
    status, why = render_eligibility(_step_row, page)
    if status:
        _event("skipped", reason=why, cost_sec=0.0)
        return RenderOutcome(status, reason=why)

    up = upgraded_material(job, job_id, stage, timeout=timeout, cookie=cookie,
                           proxy=proxy, run_dir=engine_dir)
    cost = float(up.get("cost_sec") or 0)
    if up.get("already"):
        why = str(up.get("already") or "这一页已经是渲染后的材料")
        _event("skipped", reason=why, cost_sec=cost)
        return RenderOutcome("already", reason=why, cost_sec=cost)
    if not up or up.get("skipped"):
        why = str((up or {}).get("skipped") or "渲染没有返回材料")
        _event("skipped", reason=why[:200], cost_sec=cost)
        return RenderOutcome("skipped", reason=why, cost_sec=cost)
    settled = up.get("settled")
    settle_reason = str(up.get("settle_reason") or "")
    settle_idle = up.get("settle_idle_ms")
    _event("rendered", cost_sec=cost, material_kind=up.get("kind"),
           settled=settled, settle_reason=settle_reason,
           settle_idle_ms=settle_idle)
    if settled is False:
        _event("unsettled", cost_sec=cost,
               reason=unsettled_note(settle_reason, settle_idle),
               settle_reason=settle_reason, settle_idle_ms=settle_idle,
               settle_samples=up.get("settle_samples"))
    return RenderOutcome("upgraded", material=up, cost_sec=cost,
                         reason=unsettled_note(settle_reason, settle_idle)
                         if settled is False else "")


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
