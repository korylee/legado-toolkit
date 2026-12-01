# -*- coding: utf-8 -*-
"""一键生成源：搜索 → 详情 → 目录 → 正文，**每段 AI 补全后立即重跑验收，通过才进下一段**。

与 `services/add_source.py` 的区别：那条是**纯程序正则推断**（`core.build`），动态站推不出来时
会产出一个空源还报成功（实测 2026-10-27 发发漫画：`searchUrl` 与全部规则为空、`rc=0`）。
这条路复用今天验证过的四段链路：材料由引擎取、规则由模型写、**可不可用由重跑验收判**。

编排放在后端而不是前端：四段串起来几十秒到几分钟，状态要能取消、能重挂、刷新不丢——
那是 `jobs` 表的职责（AGENTS #25）。

每段的三件事分工固定（AGENTS #3）：
  - 免费段（`core.autofill.autofill_detail`）能定的不发模型；
  - 模型只提议，`rule_try` 有否决权（`core.agent_loop.run_loop`）；
  - **验收一律是单步调试**——快验通过不等于可用。
"""
from __future__ import annotations

import asyncio
import copy
import json
import pathlib
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from backend.jobs import runner, run_events, stage_pipeline
from backend.jobs.stage_pipeline import (
    StageFill,
    StageMaterial as _Stage,
    plan_stage,
    read_material,
    _apply_rules,
    _debug_once,
    _entry_facts,
    _rejected_evidence,
    _stage_failure,
    _weak_search_evidence,
    field_states,
)
from core.debug_result import page_of, step_of
from core.paths import data_dir, job_run_dir
from core.quality import segment_usable


#: 一段最多补几轮（模型有随机性：同一提示词可能第一次给导航栏、第二次给对的容器）。
#: 每轮 = 一次模型调用 + 一次重跑，代价远小于把整条生成判死；但不无限重试——
#: 两轮都不对，说明这是「这一类站点模型搞不定」，如实停下来交给人。
STAGE_RETRIES = 2

#: 四段的顺序与「这一段用上一段的哪个字段当入口」。`k` 是 `structured` 里的键。
#: **顺序不能换**：详情页地址来自搜索段、目录页地址来自详情段、正文地址来自目录段。
#:
#: 第 4 列是**怎么起跑**：`"keyword"` = 交给 App 一个关键词，让它按源里的 `searchUrl`
#: 自己搜；`"url"` = 从上一段产出的地址起跑。App 的 key 语法里搜索目标的 key 就是
#: **关键词原文**，不是 URL——实测 2026-10-27：拿搜索页 URL 当 key 时源被判成书 URL，
#: App 直接走详情链路，结果里根本没有 search 步。
STAGES: Tuple[Tuple[str, str, str, str], ...] = (
    ("search", "", "", "keyword"),
    ("bookUrl", "items", "book_url", "url"),
    ("toc", "", "toc_url", "url"),
    # 正文用目录第一条的地址，由 `_entry_url` 现算（结构里没有）
    # 正文段要从**章节点**起跑：App 判它是正文步靠 key 的 `--` 前缀
    # （`core.debug_keys.is_content_key`）。裸地址只会被当书 URL 再走一遍详情/
    # 目录链——实测 2026-10-27：结果里只有 bookUrl/toc 两步，没有 content。
    ("content", "chapters", "chapter_url", "chapter"),
)


def run_dir_of(job_id: str) -> pathlib.Path:
    """这个任务的运行目录（同 `agent_loop_job` 的约定：`runs/generate-<job_id>`）。"""
    return job_run_dir("generate", job_id, data_dir())


#: 等待期间每多少秒写一条事件：用户要看得见「在等引擎」，而不是进度条不动
_BUSY_NOTICE_INTERVAL = 10.0


async def _prepare_engine(job_id: str, run_dir: pathlib.Path) -> Dict[str, Any]:
    """把本机引擎准备好（能复用就复用）。返回 `jvm_daemon.prepare` 的四档结果。

    ``ready`` 秒回；``started`` 是这次真的点火（那 40 秒花在这里，而不是第一段里）；
    ``busy`` 说明引擎正在给别人跑，有界等待并写事件；``failed`` 带原文，调用方停住。
    """
    from core import jvm_daemon

    runner.update_phase(job_id, "preparing_engine")
    run_events.append_state(run_dir, 'engine', 'preparing')
    t0 = time.monotonic()
    waited = {"next": _BUSY_NOTICE_INTERVAL}

    def _notice(elapsed: float) -> None:
        if elapsed < waited["next"]:
            return
        waited["next"] += _BUSY_NOTICE_INTERVAL
        run_events.append_state(run_dir, 'engine', 'waiting', elapsed_sec=round(elapsed, 1))

    try:
        prep = await asyncio.to_thread(
            jvm_daemon.prepare, busy_wait_sec=jvm_daemon.DAEMON_BUSY_WAIT_SEC,
            on_wait=_notice)
    except Exception as exc:  # `prepare` 声称永不抛，真抛了也要留住原因（AGENTS #4）
        prep = {"outcome": "failed", "reason": "%s: %s" % (type(exc).__name__, exc)}
    cost = round(time.monotonic() - t0, 1)
    run_events.append_state(run_dir, 'engine', 'prepared', outcome=str(prep.get("outcome") or ""), cost_sec=cost, reason=str(prep.get("reason") or "")[:200])
    return prep


def _entry_url(structured: Dict[str, Any], group: str, key: str) -> str:
    """从上一段的 `structured` 里取下一步的入口地址。

    `items` 与 `chapters` 都是**条目列表**：取第一条的对应字段。空 = 上一段其实没产出
    可用的入口（`verdict=pass` 但列表为空是可能的：规则对了、这页确实没有结果）。
    """
    rows = structured.get(group)
    if not isinstance(rows, list):
        return ""
    for row in rows:
        if isinstance(row, dict):
            got = str(row.get(key) or "").strip()
            if got:
                return got
    return ""


def _next_url(stage: str, structured: Dict[str, Any],
              current_url: str = "") -> str:
    """这一段跑完后，下一段从哪个地址起。空 = 到此为止（content 是最后一段）。

    ``bookUrl`` 段取不到 `toc_url` 时**沿用详情页地址**：App 自己就是这么做的
    （上游 `BookInfo` 的 `tocUrl` 为空 → 拿书页当目录页），而且很多站的章节列表
    就内嵌在详情页里。在这里返回空会把链断在详情段。
    """
    if stage == "search":
        # **必须补绝对**：搜索段的 `book_url` 规则常取到相对路径（`tag.a@href` → `/comic/xxx`），
        # 而下一段拿它当调试 key 起跑——相对地址引擎不成地址，结果里根本没有 bookUrl 步。
        # 与下面 toc 段同一个理由、同一个函数。
        return _abs_url(_entry_url(structured, "items", "book_url"), current_url)
    if stage == "bookUrl":
        return str(structured.get("toc_url") or "").strip() or current_url
    if stage == "toc":
        return _abs_url(_entry_url(structured, "chapters", "chapter_url"), current_url)
    return ""


def _abs_url(url: str, base: str) -> str:
    """相对地址补绝对，**保留**规则产出的 `,{json}` 选项尾巴。

    **不能复用 `core.urls.rule_url`**：那个函数是「我们自己发请求前」用的，会剥选项
    （AGENTS #20）。这里的产物是交给 App 的调试 key——选项（如 `webView`）正是 App
    要读的，剥掉就变成「没渲染就起跑」。方向相反，理由必须留在注释里，否则下一个人
    会照 #20 把它改回收割版。

    不补绝对则正文段会拿相对路径起跑，App 判不出它「从章节点起跑」——实测
    2026-10-27 结果里根本没有 content 步。
    """
    from core.urls import RuleCarrier, abs_url

    bare, tail = RuleCarrier.split_raw(str(url or ""))
    if not bare:
        return ""
    out = abs_url(str(base or ""), bare)
    return out + ("," + tail if tail is not None else "")


def stage_needs_render(result: Any, stage: str) -> bool:
    """这一段的结果里，这一步的材料是不是判成「先渲染」。

    判据只有一份（`core.page_layer.material_verdict`）：材料种类取自页面上的事实
    （`page["material_kind"]`），不在这里另判一遍「渲染了没有」。
    """
    from core.jvm_debug import material_kind
    from core.page_layer import VERDICT_NEEDS_RENDER, material_verdict

    page = page_of(result, step_of(result, stage))
    if not page:
        return False
    return material_verdict(page.get("page_layer"), material_kind(page)) ==         VERDICT_NEEDS_RENDER


async def _add_login_check(source: Dict[str, Any], url: str, stage: str, timeout: int,
                           job_id: str, run_dir: pathlib.Path) -> str:
    """这一步被验证页拦住时，让模型写一条**源级**过验证规则（`loginCheckJs`）。

    返回值是 JS 正文（空串 = 没写出来）。**不在这里验收**：源级字段没法快验——它对不对
    只能靠「落进去再跑一次这段」看出来（分钟级），那是调用方接着做的事。

    为什么是源级字段而不是每段各写一段 `<js>`：`loginCheckJs` 在 `WebBook` 里有 7 处调用，
    覆盖搜索/详情/目录/正文/发现；写进某一段的取值规则里，只有那一段能过验证，其余段
    照样被拦（只给 bookList 写过验证时，正文段仍会拿到挑战页）。
    """
    from core.repair.llm import LLMClient

    #: 材料取自**这一次的调试结果**：它才是之所以判成拦截的那份东西
    result = await _debug_once(source, url, stage, timeout, job_id, run_dir)
    step = step_of(result, stage, {})
    page = page_of(result, step, {})
    material = str(page.get("html") or "")[:2000]
    if not material.strip():
        return ""
    prompt = ("站点返回了下面这份材料，而不是正常的站点数据：\n\n%s\n\n"
              "这是站点的浏览器验证（反爬挑战）。请为这个源写 `loginCheckJs`：\n"
              "它在每段拿到响应后、解析前执行，**返回值必须是一个响应对象**（不是字符串）。\n\n%s\n\n"
              "只输出 JS 本身，不要解释，不要包 <js> 标签。" % (material, _LOGIN_CHECK_RULES))
    run_events.append_state(run_dir, 'login_check', 'running', stage=stage)
    try:
        text = await LLMClient().chat("你是书源规则助手，熟悉 Legado 的源级字段与 JS 扩展。",
                                      prompt)
    except Exception as exc:      # 模型不可用不是「源不行」，如实记下来
        run_events.append_state(run_dir, 'login_check', 'failed', stage=stage, reason="%s: %s" % (type(exc).__name__, str(exc)[:120]))
        return ""
    from core.autofill import normalize_field_rule

    rule = normalize_field_rule("loginCheckJs", text)
    if not rule:
        run_events.append_state(run_dir, 'login_check', 'failed', stage=stage, reason="模型没有给出规则")
    return rule





async def _retry_toc_candidate(source: Dict[str, Any], alt: List[Dict[str, Any]],
                                toc_start: str, *, timeout: int, job_id: str,
                                run_dir: pathlib.Path, site_url: str,
                                current_url: str) -> Dict[str, Any]:
    """应用一个 toc 备选并重跑目录；成功返回新源与下一段入口。"""
    source = _apply_rules(source, "toc", alt)
    toc_result = await _debug_once(source, toc_start, "toc", timeout, job_id, run_dir)
    toc_ok, toc_why = segment_usable(
        "toc", toc_result, site_url,
        source_type=int(source.get("bookSourceType") or 0),
        rule=str((source.get("ruleContent") or {}).get("content") or ""))
    if not toc_ok:
        return {"ok": False, "source": source, "why": toc_why}
    step = step_of(toc_result, "toc", {})
    return {"ok": True, "source": source, "url": str(step.get("url") or ""),
            "next_url": _next_url("toc", step.get("structured") or {}, current_url)}


async def _pick_books_for_toc(source: Dict[str, Any], structured: Dict[str, Any],
                             proxy: str, run_dir: pathlib.Path) -> Dict[str, Any]:
    """从搜索结果里挑**样本书**：章节最多的（主样本）与最少的（守卫样本）。

    为什么不是「第一条」：目录规则要在一整个站的模板上成立，而模板的差异恰好体现在
    「章节多 / 章节少」两端——长书页多一个完整目录区块，短书页只有「最新章节」。只在一条
    样本上验过的规则，换一本书就会取 0 条（实测小爱漫画：长书 33 话有 `#chapter-grid`，
    短书 7 话没有这个 id，`ul#chapter-grid > li` 直接 TocEmpty）。

    这里只做静态抓取 + 本地数条目（不跑引擎），所以可以一次看 4~5 本；引擎只在最终
    候选确定后跑两次（主样本 + 守卫样本）。
    """
    from core.fetch import fetch as _fetch
    from core.proxy_policy import proxy_for_source
    from core.repair.list_candidates import list_candidates

    urls = [str(it.get("book_url") or "").strip() for it in (structured.get("items") or [])
            if isinstance(it, dict)]
    urls = [u for u in urls if u][:5]
    if len(urls) < 2:
        return {"primary": urls[0] if urls else "", "guard": "", "scores": {}}
    px = proxy or str(proxy_for_source(source) or "")
    scores: Dict[str, int] = {}
    htmls: Dict[str, str] = {}
    for u in urls:
        try:
            # `core.fetch.fetch` 直接返回 HTML 字符串（要 metadata 用 `fetch_ex`）。
            html = str(await asyncio.to_thread(_fetch, u, source=source,
                                              proxy=px) or "")
            htmls[u] = html
            cands = list_candidates("toc", html)
            scores[u] = int(cands[0]["items"]) if cands else 0
        except Exception:
            scores[u] = 0
    # 静态抓取全都失败（分数全 0）：**不选书**——不能因为抓不到就悄悄换掉入口，
    # 用户看到的「从搜索结果第一条开始」必须保持。
    if not any(scores.values()):
        run_events.append_state(run_dir, 'candidate', 'skipped', stage="toc",
                                reason="静态抓取不可用，未选书（仍用搜索结果第一条）")
        return {"primary": "", "guard": "", "guard_html": "", "scores": scores}
    best = max(scores, key=lambda k: scores[k])
    worst = min(scores, key=lambda k: scores[k])
    run_events.append_state(run_dir, 'candidate', 'accepted', stage="toc",
                            note="选书：主样本 %s（%d 条）、守卫 %s（%d 条）"
                                 % (best, scores[best], worst, scores[worst]))
    guard = worst if worst != best else ""
    return {"primary": best, "guard": guard,
            "guard_html": htmls.get(guard, "") if guard else "", "scores": scores}

async def _apply_required_header(source: Dict[str, Any], outcome: Dict[str, Any],
                                 start: str, stage: str, timeout: int,
                                 job_id: str, run_dir: pathlib.Path) -> Dict[str, Any]:
    """把探测给出的请求头落进源，并复核；返回 ``{status, source, scope, reason}``。

    复核判据按落点分：图片级只影响图片请求，重探一次即可；源级会带到所有请求，
    必须跑整链。复核不过就回滚（``source`` 保持原样），并在事件里说清。
    """
    from core.header_apply import apply_required_header, plan_scope

    required = dict((outcome or {}).get("required_header") or {})
    if str((outcome or {}).get("status") or "") != "usable" or not required:
        return {"status": "already", "source": source, "scope": "", "reason": ""}

    # 复核粒度由**落点**决定，而落点由 `plan_scope` 声明（不再回头嗅探规则文本）。
    scope = plan_scope(source, required)

    async def verify(patched: Dict[str, Any]):
        if scope == "image":
            checked = await _debug_once(patched, start, stage, timeout, job_id, run_dir)
            reprobe = await asyncio.to_thread(
                stage_pipeline.content_outcome_for, patched, start, stage, checked,
                shape_verified=True)
            ok = str(reprobe.get("status") or "") == "usable"
            return ok, "" if ok else "图片地址仍未通过复核"
        after = await _debug_once(patched, start, "search", timeout, job_id, run_dir)
        ok, why = segment_usable("search", after, str(patched.get("bookSourceUrl") or ""),
                                 source_type=int(patched.get("bookSourceType") or 0))
        return ok, why

    applied = apply_required_header(source, required, scope=scope, verify=verify)
    run_events.append_state(run_dir, 'material', 'header_applied', stage=stage,
                            status=applied.status, scope=applied.scope,
                            written=applied.written, reason=applied.reason[:160])
    return {"status": applied.status, "source": applied.source or source,
            "scope": applied.scope, "reason": applied.reason}

@runner.register("generate_source")
async def run_generate_job(job_id: str, st: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """一键生成：四段逐步补全与验收，任一段不过就停在那里并把原因交出去。"""
    from core import settings_store
    from core.settings_store import resolve_proxy

    run_dir = run_dir_of(job_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    url = str(payload.get("url") or "").strip()
    keyword = str(payload.get("keyword") or "").strip()
    source: Dict[str, Any] = payload.get("source") or {}
    #: 各段解析后的地址（落 webView 时复核要用「产出地址的那一步」的地址）
    stage_urls: Dict[str, str] = {}
    # `searchUrl` 必须**先有**：App 靠它去搜索，没有它连搜索步都起不来（实测 2026-10-27：
    # 只给关键词时那条链根本没有 search 步）。模板从用户给的搜索页地址推——`{{key}}`
    # 的位置就是关键词原来的位置，这是 `core.build` 现成的推断（一键生成源原本也用它）。
    if not str(source.get("searchUrl") or "").strip():
        from core.build import make_search_url_template

        try:
            source = {**source, "searchUrl": make_search_url_template(url, keyword)}
        except Exception as exc:  # 推不出来要说出来，不静默带着空 searchUrl 往下跑
            run_events.append_state(run_dir, 'job', 'failed', reason=str(exc)[:160])
            return {"passed": False, "stop_reason": "推不出 searchUrl：%s" % str(exc)[:160],
                    "stages": [], "source": source}
    timeout = int(payload.get("timeout") or 120)
    conf = settings_store.load().get("jvm", {})

    site_url = str(source.get("bookSourceUrl") or "").strip()
    # 段名清单随首帧下发：前端要按它把「还没跑到的段」也画出来（失败就 break，
    # 后面的段不会再有事件）。**清单不在前端抄一份**——加段时两边会不同步。
    run_events.append_state(run_dir, 'job', 'running', url=url, keyword=keyword, stages=[s[0] for s in STAGES])
    # **先点火再跑四段**：第一次调试要现拉引擎（实测 41.5 秒，之后每段只要 2~7 秒）。
    # 不预热的话那 41 秒会算在「搜索段进行中」里——用户只看到一段卡了 81 秒，
    # 分不清是在等引擎还是在补规则。拎出来以后它是**一次性的、能解释的**一步。
    prep = await _prepare_engine(job_id, run_dir)
    if prep.get("outcome") == "failed":
        stop_reason = "引擎准备失败：%s" % (prep.get("reason") or "未知原因")
        run_events.append_state(run_dir, 'job', 'failed', passed=False, stages_count=0, stages=[s[0] for s in STAGES], stop=stop_reason[:200])
        return {"passed": False, "stop_reason": stop_reason, "stages": [], "source": source}

    stages_out: List[Dict[str, Any]] = []
    stop_reason = ""
    current_url = url
    content_index = next(i for i, row in enumerate(STAGES) if row[0] == "content")
    toc_entry_index = -1
    toc_alternatives: List[Dict[str, Any]] = []
    guard_book_url = ""
    guard_html = ""
    toc_start = ""
    stage_index = 0
    while stage_index < len(STAGES):
        stage, _group, _key, how = STAGES[stage_index]
        # 起跑点分派（判据都在 `core.debug_keys`）：
        #   keyword —— 搜索目标的 key 是**关键词原文**，App 按源里的 searchUrl 自己搜
        #   chapter —— 正文目标要 `--` 前缀，不然 App 把它当书 URL 重走详情链
        #   url     —— 其余段直接用上一段产出的地址
        if how == "keyword":
            start = keyword
        elif how == "chapter":
            from core.debug_keys import build_key

            start = build_key("content", current_url) if current_url else ""
        else:
            start = current_url
        if not start:
            stop_reason = "上一段没有产出下一段的入口地址"
            run_events.append_state(run_dir, 'stage', 'skipped', stage=stage, reason=stop_reason)
            break
        # 段级进度写全三个字段：界面据此画进度（不再解析事件流自己数）
        runner.update_stage(job_id, stage_index, len(STAGES), stage)
        run_events.append_state(run_dir, 'stage', 'running', stage=stage, action='started', start=start)
        try:
            fill = await plan_stage(await read_material(
                source, start, stage, timeout, job_id, run_dir,
                guard_html=guard_html if stage == "toc" else ""))
        except Exception as e:  # 原因要走到界面（AGENTS #4）
            stop_reason = "%s 段补全没跑成：%s: %s" % (stage, type(e).__name__, str(e)[:160])
            run_events.append_state(run_dir, 'stage', 'failed', stage=stage, reason=stop_reason)
            stages_out.append({"stage": stage, "ok": False, "reason": stop_reason})
            break
        # 这一段被站点拦住了（材料是验证页/挑战页，不是站点数据）：**不按这份材料写规则**。
        # 若源里还没有源级过验证规则，就写一条再重跑这一段——那时引擎会自己拉起浏览器过验证，
        # 拿到的才是真实页面。源级字段改在这里，因为本循环的 `source` 本来就在累积
        # （下一句 `_apply_rules` 也是同一个理由）。
        if fill.blocked and not str(source.get("loginCheckJs") or "").strip():
            written = await _add_login_check(source, start, stage, timeout, job_id, run_dir)
            if written:
                source = dict(source, loginCheckJs=written)
                run_events.append_state(run_dir, 'login_check', 'done', stage=stage, rule=written)
                fill = await plan_stage(await read_material(
                    source, start, stage, timeout, job_id, run_dir))
        if fill.blocked:
            # 走到这里说明：源里本来有 loginCheckJs 却仍被拦，或刚写的那条也没能过验证。
            # 两种情况下一步都相同——交给人工，不在自动链里反复重试。
            stop_reason = ("%s 段被站点的验证页拦住（%s）——这一段需要人工过验证后再生成"
                           % (stage, fill.blocked))
            run_events.append_state(run_dir, 'stage', 'failed', stage=stage, reason=stop_reason)
            stages_out.append({"stage": stage, "ok": False, "reason": stop_reason})
            break
        if stage == "search" and not fill.rows:
            from backend.jobs.debug_materials import repair_search_encoding

            repaired = repair_search_encoding(source, fill.result, keyword=keyword,
                                              timeout=timeout)
            if repaired is not None:
                if repaired.status == "applied":
                    source = repaired.source or source
                    fill = await plan_stage(await read_material(
                        source, start, stage, timeout, job_id, run_dir,
                        result=repaired.result))
                    run_events.append_state(run_dir, 'stage', 'charset_applied', stage=stage)
                else:
                    stop_reason = ("搜索页是编码跳转壳，但 charset 落源未通过：%s"
                                   % repaired.reason)
                    run_events.append_state(run_dir, 'stage', 'failed', stage=stage,
                                            reason=stop_reason)
                    stages_out.append({"stage": stage, "ok": False, "reason": stop_reason})
                    break
        result, rows, fill_reason, verified = (fill.result, fill.rows, fill.reason, fill.verified)
        provisional = bool(fill.provisional)
        content_outcome = None
        # **先把这一轮接受的规则写进源，再重跑**——验收的对象是「落了规则的源」，
        # 而不是「还没写规则的源」。顺序反了会把「规则还没生效」判成「这一段不合格」
        # （实测 2026-10-27：补全出了 book_list，却因为源里还没有它而 verdict=unknown）。
        source = _apply_rules(source, stage, rows)
        run_events.append_state(run_dir, 'stage', 'running', stage=stage, action='rules_applied', fields=[r.get("field") for r in rows])
        # 正文用 `webJs`、或规则是在**渲染后的材料**上写出来的，URL 必须挂
        # `{"webView":true}` 才会执行/成立（否则静默退回静态占位页）。
        if fill.needs_webview or (stage == "content" and any(
                str(r.get("field")) == "webJs" for r in rows)):
            from core.urls import ensure_option

            after, state, why = ensure_option(start, "webView", True)
            if why:
                raise RuntimeError("正文地址带了解不出的选项，没法挂 webView：%s" % why)
            if state != "already":
                start = after
                run_events.append_state(run_dir, 'stage', 'running', stage=stage, action='webview_url', url=start[:140])
        if stage == "toc":
            toc_start = start
        if not rows:
            stop_reason = fill_reason or "没有可用的规则"
            run_events.append_state(run_dir, 'stage', 'failed', stage=stage, reason=stop_reason)
            stages_out.append({"stage": stage, "ok": False, "reason": stop_reason})
            break
        if verified and not provisional:
            # 补全段已经把这份规则落到源上跑过引擎并过验收；同一份规则不必再跑一遍。
            ok, why = True, ""
            run_events.append_state(run_dir, 'stage', 'done', stage=stage)
        else:
            # 这一段**重验一次**（暂定结论必须落规则后再验）：`result` 仍用补全段的那份，
            # 它才是「这一段取到了什么」的产物；重验结果只用来判 ok/why。
            checked = await _debug_once(source, start, stage, timeout, job_id, run_dir)
            ok, why = segment_usable(stage, checked, site_url,
                                     source_type=int(source.get("bookSourceType") or 0),
                                     rule=str((source.get("ruleContent") or {}).get("content") or ""))
            guard = await _debug_once(source, "++" + guard_book_url, "toc",
                                     timeout, job_id, run_dir)
            g_ok, g_why = segment_usable(
                "toc", guard, site_url,
                source_type=int(source.get("bookSourceType") or 0),
                rule=str((source.get("ruleContent") or {}).get("content") or ""))
            if not g_ok:
                ok = False
                why = ("目录规则只在「章节最全」的书上成立（另一本取到 0 条）：%s"
                       % str(g_why or "")[:120])
                run_events.append_state(run_dir, 'candidate', 'weak', stage="toc",
                                        reason=why[:160])
        # 模型有随机性（同一个提示词，`book_list` 有时给对的、有时给导航栏——实测
        # 2026-10-27 五次里错两次）。落规则后不通过就**再补一轮**：一轮补全 = 一次模型
        # 调用 + 几次快验，代价远小于把整条生成判死。上限两轮，仍不过就如实停在这里。
        for _retry in range(1, STAGE_RETRIES):
            if ok:
                break
            # 负样本必须取自**落规则后重跑的那次**（`result` 此时已是它）：补全前那份
            # 源里还没有规则，`structured.total` 恒为 0——拿它去告诉模型「你上次选中 0 条」
            # 等于什么也没说，模型只会再赌一次同样的选择（实测 2026-10-27）。
            evidence = _rejected_evidence(stage, rows, result)
            run_events.append_state(run_dir, 'stage', 'running', stage=stage, action='retry', round=_retry, reason=why[:120], rejected=[e["rule"] for e in evidence])
            try:
                retry = await plan_stage(await read_material(
                    source, start, stage, timeout, job_id, run_dir, evidence))
            except Exception as exc:
                why = "重试没跑成：%s" % str(exc)[:120]
                break
            if not retry.rows:
                if retry.reason:
                    why = "%s；重试未生成规则：%s" % (why, retry.reason)
                break
            rows = retry.rows
            source = _apply_rules(source, stage, rows)
            if retry.verified:
                ok, why = True, ""
            else:
                result = await _debug_once(source, start, stage, timeout, job_id, run_dir)
                ok, why = segment_usable(stage, result, site_url,
                                 source_type=int(source.get("bookSourceType") or 0),
                                 rule=str((source.get("ruleContent") or {}).get("content") or ""))
        header_apply = None
        if stage == "content" and ok:
            from backend.jobs.stage_pipeline import content_outcome_for

            content_outcome = content_outcome_for(source, start, stage, result, facts={},
                                                    shape_verified=True)
            if content_outcome.get("status") == "unverifiable":
                run_events.append_state(run_dir, 'candidate', 'skipped', stage=stage,
                                        reason="图片地址本机无法判定：%s" % str(content_outcome.get("why") or "")[:120])
            # 探测给出的「源需要的头」直接落进源：生成出来的源不该留一个待办给用户。
            # 复核在 apply 内部：图片级只重探，源级跑整链；不过就回滚。
            header_apply = await _apply_required_header(
                source, content_outcome, start, stage, timeout, job_id, run_dir)
            source = header_apply.get("source") or source
        # search 仍有硬闸（书名不命中搜索词多半是导航/页脚）；toc 不再在这里判死：
        # 目录正确性由正文段确认，失败时回退 fill.alternatives。
        if ok and stage == "search":
            facts = _entry_facts(stage, result, {}, keyword=keyword)
            if _weak_search_evidence(facts):
                ok = False
                why = "证据不足：书名与搜索词的相关性过低（可能选中导航/页脚）"
                run_events.append_state(run_dir, 'candidate', 'weak', stage=stage, items=facts["items"], keyword_hits=facts["keyword_hits"])
        if stage == "toc" and provisional:
            toc_entry_index = len(stages_out)
            toc_alternatives = list(fill.alternatives)
        entry = {"stage": stage, "ok": ok, "reason": why,
                 "content_outcome": content_outcome,
                 "header_apply": header_apply,
                 "fields": field_states(rows)}
        if provisional:
            entry["provisional"] = True
        stages_out.append(entry)
        # 正文通过 = 目录确认；toc 暂定不在这里判死。
        if stage == "content" and ok and toc_entry_index >= 0:
            toc_entry = stages_out[toc_entry_index]
            if toc_entry.get("provisional"):
                toc_entry["provisional"] = False
                toc_entry["confirmed_by"] = "content"
                run_events.append_state(run_dir, 'stage', 'confirmed', stage="toc", by="content")
        if not ok and stage == "content" and toc_alternatives:
            content_entry = stages_out.pop()
            retried = False
            while toc_alternatives:
                alt = toc_alternatives.pop(0)
                attempt = await _retry_toc_candidate(
                    source, alt, toc_start, timeout=timeout, job_id=job_id,
                    run_dir=run_dir, site_url=site_url, current_url=current_url)
                if not attempt["ok"]:
                    run_events.append_state(run_dir, 'stage', 'fallback_failed',
                                            stage="toc", reason=str(attempt["why"])[:120])
                    continue
                source = attempt["source"]
                stage_urls["toc"] = attempt["url"]
                current_url = attempt["next_url"]
                stages_out[toc_entry_index] = {
                    "stage": "toc", "ok": True, "reason": "目录候选已回退",
                    "content_outcome": None, "provisional": True,
                    "alternatives_left": len(toc_alternatives),
                    "fields": field_states(alt),
                }
                run_events.append_state(run_dir, 'candidate', 'fallback', stage="toc",
                                        reason="正文失败，换下一目录候选",
                                        alternatives_left=len(toc_alternatives))
                stage_index = content_index
                retried = True
                break
            if retried:
                continue
            stages_out.append(content_entry)
        if not ok:
            reason, unverified, fail_codes = _stage_failure(rows, why)
            run_events.append_state(run_dir, 'stage', 'failed', stage=stage, reason=reason, fields=len(rows), unverified=unverified, fail_codes=fail_codes)
            stop_reason = reason
            break
        # 落规则后重跑一次：**这才是验收**（快验只回答「选不选得中」）。下一段的入口
        # 也从这个结构化结果里取，不另拼地址。
        step_row = step_of(result, stage, {})
        stage_urls[stage] = str(step_row.get("url") or "")
        # 这一段判成「先渲染」→ 把这条事实落成源上的改动（判据是静态材料给的，渲染只用来
        # 让模型看得到内容）。落了之后**这一个源**在 App 里也会走渲染——否则「调试里能取到、
        # App 里还是占位图」。复核不过就不落，并如实说。
        if stage_needs_render(result, stage) or fill.needs_webview:
            # 落点：给产出这一步地址的那条 URL 规则加 `,{"webView":true}`，并在
            # **产出地址的那一步**复核（判据与写法都在 debug_materials.verify_webview）
            from backend.jobs import debug_materials as DM

            landed = await asyncio.to_thread(
                DM.verify_webview, source, stage, keyword=keyword,
                toc_url=str(stage_urls.get("toc") or stage_urls.get("bookUrl") or ""),
                explore_url=str(source.get("exploreUrl") or ""), timeout=timeout)
            if landed.status in ("applied", "already"):
                source = landed.source or source
                if landed.status == "already":
                    run_events.append_state(run_dir, 'material', 'webview_skipped', stage=stage,
                                            reason="已经配置 webView")
                else:
                    run_events.append_state(run_dir, 'material', 'webview_applied', stage=stage, path=landed.path, shape=landed.shape, before=landed.before[:200], after=landed.after[:200])
            else:
                # 没挂上要说清：不说的话用户看到的是「生成的源在 App 里读不出内容」，
                # 而看不出是「这一页要渲染、这次没落成」（AGENTS #4）
                stop_reason = "webView 复核失败：%s" % (landed.reason or "未知原因")
                stages_out[-1]["ok"] = False
                stages_out[-1]["reason"] = stop_reason
                run_events.append_state(run_dir, 'material', 'webview_rejected', stage=stage, path=str(landed.path or ""), reason=stop_reason[:200])
                run_events.append_state(run_dir, 'stage', 'failed', stage=stage, reason=stop_reason)
                break
        run_events.append_state(run_dir, 'stage', 'done', stage=stage, reason=why, fields=len(rows))
        current_url = _next_url(stage, step_row.get("structured") or {},
                                current_url)
        if stage == "search":
            picked = await _pick_books_for_toc(
                source, step_row.get("structured") or {}, "", run_dir)
            if picked.get("primary"):
                current_url = str(picked["primary"])
                guard_book_url = str(picked.get("guard") or "")
                guard_html = str(picked.get("guard_html") or "")
        stage_index += 1

    passed = (len(stages_out) == len(STAGES)
              and all(s.get("ok") for s in stages_out))
    run_events.append_state(run_dir, 'job', ('done' if passed else 'failed'), passed=passed, stages_count=len(stages_out), stages=[s[0] for s in STAGES], stop=stop_reason[:200])
    return {"passed": passed, "stop_reason": stop_reason, "stages": stages_out,
            "source": source}
