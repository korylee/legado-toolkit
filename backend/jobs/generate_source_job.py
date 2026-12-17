# -*- coding: utf-8 -*-
"""一键生成源：搜索 → 详情 → 目录 → 正文，**每段 AI 补全后立即重跑验收，通过才进下一段**。

与 `services/add_source.py` 的区别：那条是**纯程序正则推断**（`core.build`），动态站推不出来时
会产出一个空源还报成功（实测 2026-10-27 发发漫画：`searchUrl` 与全部规则为空、`rc=0`）。
这条路复用今天验证过的四段链路：材料由引擎取、规则由模型写、**可不可用由重跑验收判**。

阶段执行只有一份（`backend.jobs.stage_runner.run_stage`）：本任务只负责四段的起跑顺序、
上一段产出的入口地址与目录候选回退，不另写提示词或验收。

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
import pathlib
from typing import Any, Dict, List, Tuple

from backend.jobs import runner, run_events, stage_pipeline
from backend.jobs.stage_pipeline import field_states
from backend.jobs.stage_runner import (
    _abs_url,
    _entry_url,
    prepare_engine as _prepare_engine,
    run_stage,
)
from core.debug_result import step_of
from core.paths import data_dir, job_run_dir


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


async def _retry_toc_candidate(source: Dict[str, Any], alt: List[Dict[str, Any]],
                               toc_start: str, *, timeout: int, job_id: str,
                               run_dir: pathlib.Path, site_url: str,
                               current_url: str) -> Dict[str, Any]:
    """应用一个 toc 备选并重跑目录；成功返回新源与下一段入口。"""
    source = stage_pipeline._apply_rules(source, "toc", alt)
    toc_result = await stage_pipeline._debug_once(
        source, toc_start, "toc", timeout, job_id, run_dir)
    toc_ok, toc_why = stage_pipeline.segment_usable(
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


@runner.register("generate_source")
async def run_generate_job(job_id: str, st: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """一键生成：四段逐步补全与验收，任一段不过就停在那里并把原因交出去。"""
    run_dir = run_dir_of(job_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    url = str(payload.get("url") or "").strip()
    keyword = str(payload.get("keyword") or "").strip()
    source: Dict[str, Any] = copy.deepcopy(payload.get("source") or {})
    replace_existing = bool(payload.get("replace_existing"))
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

    # 段名清单随首帧下发：前端要按它把「还没跑到的段」也画出来（失败就 break，
    # 后面的段不会再有事件）。**清单不在前端抄一份**——加段时两边会不同步。
    run_events.append_state(run_dir, 'job', 'running', url=url, keyword=keyword,
                            stages=[s[0] for s in STAGES])
    # **先点火再跑四段**：第一次调试要现拉引擎（实测 41.5 秒，之后每段只要 2~7 秒）。
    # 不预热的话那 41 秒会算在「搜索段进行中」里——用户只看到一段卡了 81 秒，
    # 分不清是在等引擎还是在补规则。拎出来以后它是**一次性的、能解释的**一步。
    prep = await _prepare_engine(job_id, run_dir)
    if prep.get("outcome") == "failed":
        stop_reason = "引擎准备失败：%s" % (prep.get("reason") or "未知原因")
        run_events.append_state(run_dir, 'job', 'failed', passed=False, stages_count=0,
                                stages=[s[0] for s in STAGES], stop=stop_reason[:200])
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
            run_events.append_state(run_dir, 'stage', 'skipped', stage=stage,
                                    reason=stop_reason)
            break
        # 段级进度写全三个字段：界面据此画进度（不再解析事件流自己数）
        runner.update_stage(job_id, stage_index, len(STAGES), stage)
        run_events.append_state(run_dir, 'stage', 'running', stage=stage,
                                action='started', start=start)
        run = await run_stage(
            source, stage, start, timeout=timeout, job_id=job_id, run_dir=run_dir,
            keyword=keyword, guard_html=guard_html if stage == "toc" else "",
            guard_book_url=guard_book_url if stage == "toc" else "",
            replace_existing=replace_existing,
            toc_url=str(stage_urls.get("toc") or ""),
            explore_url=str(source.get("exploreUrl") or ""))
        source = run.source
        entry = {"stage": stage, "ok": run.ok, "reason": run.reason,
                 "content_outcome": run.content_outcome,
                 "header_apply": run.header_apply,
                 "fields": run.fields}
        if run.provisional:
            entry["provisional"] = True
        stages_out.append(entry)
        if stage == "toc":
            toc_start = run.start or start
        if run.provisional and stage == "toc":
            toc_entry_index = len(stages_out) - 1
            toc_alternatives = list(run.alternatives)
        # 正文通过 = 目录确认；toc 暂定不在这里判死。
        if stage == "content" and run.ok and toc_entry_index >= 0:
            toc_entry = stages_out[toc_entry_index]
            if toc_entry.get("provisional"):
                toc_entry["provisional"] = False
                toc_entry["confirmed_by"] = "content"
                run_events.append_state(run_dir, 'stage', 'confirmed', stage="toc",
                                        by="content")
        if not run.ok and stage == "content" and toc_alternatives:
            content_entry = stages_out.pop()
            retried = False
            while toc_alternatives:
                alt = toc_alternatives.pop(0)
                attempt = await _retry_toc_candidate(
                    source, alt, toc_start, timeout=timeout, job_id=job_id,
                    run_dir=run_dir, site_url=str(source.get("bookSourceUrl") or ""),
                    current_url=current_url)
                if not attempt["ok"]:
                    run_events.append_state(run_dir, 'stage', 'fallback_failed',
                                            stage="toc",
                                            reason=str(attempt["why"])[:120])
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
        if not run.ok:
            stop_reason = run.reason
            break
        step_row = step_of(run.result, stage, {})
        stage_urls[stage] = run.step_url or str(step_row.get("url") or "")
        current_url = _next_url(stage, step_row.get("structured") or {}, current_url)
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
    run_events.append_state(run_dir, 'job', ('done' if passed else 'failed'),
                            passed=passed, stages_count=len(stages_out),
                            stages=[s[0] for s in STAGES], stop=stop_reason[:200])
    return {"passed": passed, "stop_reason": stop_reason, "stages": stages_out,
            "source": source}
