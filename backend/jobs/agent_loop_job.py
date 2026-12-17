# -*- coding: utf-8 -*-
"""AI 补全也是一次任务（``kind="agent_loop"``）。

**为什么让它进 jobs 表**：一轮补全 = 若干次模型调用 + 若干次 rule_try，几十秒到
几分钟。同步请求的等待期界面上没有任何产物——「进度」只能在响应回来之后才更新，
那是假的；刷新一次进度就没了（进程外没有任何痕迹）。进表之后：

  - **逐字段事件**写进事件账本（``events.jsonl``），前端吃现成的 SSE
    （``/api/jobs/{id}/stream``）——正在提议哪个字段、哪条规则验过、取到几条，
    全是真事实；
  - **模型调用的输入输出**落 ``llm.jsonl``（提示词原文 / 模型原样输出 / 解析结果 /
    token 用量），行号即游标，与事件账本同一套读法（``/api/jobs/{id}/llm-calls``）；
  - 取消、重挂、TTL 清场、orphan 收尾全部沿用既有那套。

**不占 JVM lane**（``lane_kind`` 只影响排队档位）：rule_try 走常驻 daemon 那条通道
（`core.rule_try`），占 lane 会把「改一个字段快验一下」排在几分钟的调试后面。

失败原因纪律（AGENTS #4）：模型没配 / 调用失败 / 输出不是 JSON 的原因**原样**进
事件与结果体，不冒充「次数已用完」。
"""

from __future__ import annotations

import json
import pathlib
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.jobs import run_events, runner
from fastapi.concurrency import run_in_threadpool
from core.debug_result import page_of, step_of
from core.paths import data_dir, job_run_dir


def run_dir_of(job_id: str) -> pathlib.Path:
    """这个任务的运行目录（**约定**：``runs/agent-<job_id>``，同调试那套按任务号现算）。"""
    return job_run_dir("agent", job_id, data_dir())


def _land_webview(source: Dict[str, Any], step: str, *,
                  keyword: str, toc_url: str, explore_url: str,
                  cookie: str, proxy: str) -> Any:
    """同步入口：AI 链在 threadpool 里调它；落点/复核就是 `verify_webview`。"""
    from backend.jobs.engine_verify import verify_webview

    return verify_webview(
        source, step, keyword=keyword, toc_url=toc_url, explore_url=explore_url,
        cookie=cookie, proxy=proxy)


async def _verify_and_land_webview(
        source: Dict[str, Any], step: str, debug_result: Dict[str, Any],
        debug_job_payload: Dict[str, Any], *, fallback_keyword: str,
        run_dir: pathlib.Path) -> Dict[str, Any]:
    """把「这一步要渲染」落成源上的改动，并按**同一次调试的条件**复核。

    ``debug_result`` 必须是**这一轮的原始调试结果**：渲染升级会把材料换成渲染那一次的
    结果，而那种单步结果里往往没有目录步，复核就得多跑一整条链。
    通过 / 被拒 / 跳过三种结果各写一条事件——判据只在这一处，别处不要再判一遍。
    """
    from backend.jobs.engine_verify import verify_inputs

    verify_in = verify_inputs(source, debug_result, debug_job_payload,
                                              fallback_keyword=fallback_keyword)
    applied = await run_in_threadpool(
        _land_webview, source, step,
        keyword=verify_in["keyword"], toc_url=verify_in["toc_url"],
        explore_url=verify_in["explore_url"],
        cookie=str(debug_job_payload.get("cookie") or ""),
        proxy=str(debug_job_payload.get("proxy") or ""))
    if applied.status == "applied":
        run_events.append_state(run_dir, 'material', 'webview_applied', step=step,
                                path=applied.path, before=applied.before[:200],
                                after=applied.after[:200])
    elif applied.status == "already":
        run_events.append_state(run_dir, 'material', 'webview_skipped', step=step,
                                reason="已经配置 webView")
    else:
        run_events.append_state(run_dir, 'material', 'webview_rejected', step=step,
                                path=applied.path, reason=str(applied.reason or "")[:200])
    return applied


async def _try_fixable_source(
        debug_job: Any, step: str, debug_job_payload: Dict[str, Any],
        *, source: Dict[str, Any], fallback_keyword: str,
        run_dir: pathlib.Path) -> Optional[Dict[str, Any]]:
    """没有页面材料、但这一步标了 `fixable`：给产出这页地址的 URL 规则加渲染声明并复核。

    旧任务没有这个键 = 不可修，天然退化。**不调模型**：这一趟不需要猜。
    复核通过返回可直接当任务结果的那份 dict（前端整份回填）；否则 ``None``，
    让主函数照旧落到「这一步没有页面材料」——界面看到缺材料 + 被拒事件，不是假成功。
    """
    probe: Dict[str, Any] = {}
    if isinstance(debug_job, dict):
        try:
            probe = json.loads(debug_job.get("result_json") or "{}")
        except ValueError:
            probe = {}
    probe_row = step_of(probe, step, {})
    probe_page = page_of(probe, probe_row)
    if str((probe_page or {}).get("html") or "").strip():
        return None                      # 有材料：走正常的补全路径
    if probe_row.get("fixable") is not True:
        return None
    fixed = await _verify_and_land_webview(
        source, step, probe, debug_job_payload,
        fallback_keyword=fallback_keyword, run_dir=run_dir)
    if fixed.status != "applied":
        return None
    return {"step": step, "fixed": True, "path": fixed.path,
            "before": fixed.before, "after": fixed.after,
            "source": fixed.source, "fields": []}


#: 重试负样本上限：suggest._sec_rejected 只展示前 4 条，留点余量即可。
_REJECTED_LIMIT = 8


def _empty_attempt() -> Dict[str, Any]:
    """一条字段尝试记录的空形状（**唯一一处**，别在各处重写字典字面量）。"""
    return {"tried": [], "observed": "", "terminal": ""}


def _attempt_slot(attempts: Dict[str, Dict[str, Any]], field: Any) -> Dict[str, Any]:
    return attempts.setdefault(str(field), _empty_attempt())


def _rejected_from_prev_job(prev_job_id: str, fields: Optional[List[str]],
                            store: Any, *, debug_job_id: str = "", step: str = ""
                            ) -> Tuple[List[Dict[str, Any]], str]:
    """上一轮的**尝试记录** → 这一轮的负样本。返回 (负样本, 原因码)。

    数据源是上一轮结果体的 attempts[field].tried（P3 落的），不再解析事件账本。
    同源校验读结果体自带的 debug_job_id/step——不是同一次调试/同一步的尝试不采用，
    免得把别的页的失败方向喂给模型。原因码（not_agent_loop / wrong_source /
    no_attempts / no_tried）交给消费侧取词（AGENTS #24④）；首轮（prev 空）返回
    ([], "") 不算缺反馈。
    """
    if not prev_job_id:
        return [], ""
    prev = store.get_job(prev_job_id) if hasattr(store, "get_job") else None
    if not isinstance(prev, dict) or str(prev.get("kind") or "") != "agent_loop":
        return [], "not_agent_loop"
    try:
        result = json.loads(prev.get("result_json") or "{}")
    except (TypeError, ValueError):
        return [], "no_attempts"
    if not isinstance(result, dict):
        return [], "no_attempts"
    if (str(result.get("debug_job_id") or "") != str(debug_job_id or "")
            or str(result.get("step") or "") != str(step or "")):
        return [], "wrong_source"
    attempts = result.get("attempts") if isinstance(result.get("attempts"), dict) else {}
    if not attempts:
        return [], "no_attempts"
    wanted = {str(f) for f in (fields or [])}
    seen: set = set()
    out: List[Dict[str, Any]] = []
    for field, a in attempts.items():
        if wanted and str(field) not in wanted:
            continue
        if not isinstance(a, dict):
            continue
        observed = str(a.get("observed") or "")[:120]
        for t in (a.get("tried") or []):
            if not isinstance(t, dict) or t.get("ok"):
                continue                   # 只回失败的尝试
            rule = str(t.get("rule") or "").strip()
            if not rule or rule in seen:
                continue
            seen.add(rule)
            count = t.get("count")
            out.append({"rule": rule,
                        "count": int(count) if isinstance(count, int) and not isinstance(count, bool) else 0,
                        "samples": [observed] if observed else []})
            if len(out) >= _REJECTED_LIMIT:
                break
        if len(out) >= _REJECTED_LIMIT:
            break
    if not out:
        return [], "no_tried"
    return out, ""


def _record_attempt(attempts: Dict[str, Dict[str, Any]], entity: str, to: str,
                    data: Dict[str, Any]) -> None:
    """把逐字段事件里的「这次试了什么 / 结果如何」收成机器可读的尝试记录。

    数据源就是循环已经发出的事件（candidate.tried / accepted / blocked、ai_call.failed），
    不另存一份——避免事件账本与结果体各写一遍（AGENTS #10）。
    """
    field = str(data.get("field") or "")

    if entity == "candidate" and to == "tried" and field:
        _attempt_slot(attempts, field)["tried"].append({
            "rule": str(data.get("rule") or ""),
            "ok": bool(data.get("ok")),
            "count": int(data.get("count") or 0),
            "error": str(data.get("error") or "")[:200],
        })
    elif entity == "candidate" and to == "accepted" and field:
        _attempt_slot(attempts, field)["terminal"] = (
            "pending_engine" if data.get("pending_engine") else "accepted")
    elif entity == "candidate" and to == "blocked" and field:
        _attempt_slot(attempts, field)["terminal"] = "need_material"
    elif entity == "ai_call" and to == "failed":
        reason = str(data.get("reason") or "")[:200]
        if field:
            # 逐字段失败（候选都不中）：不是模型停，终态由 finalize 按「试过没中」定
            a = _attempt_slot(attempts, field)
            a["observed"] = a["observed"] or reason
            a["terminal"] = a["terminal"] or "no_candidate"
        else:
            # 整族/整段模型停（没配 / 调用失败 / 没给候选）
            for f in (data.get("fields") or []):
                a = _attempt_slot(attempts, f)
                a["terminal"] = a["terminal"] or "model_unavailable"
                a["observed"] = a["observed"] or reason


def _finalize_attempts(attempts: Dict[str, Dict[str, Any]], wants: Any,
                       budget: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """给还没落终态的字段定一个：模型停 / 试过没中 / 预算耗尽。"""
    stop = str((budget or {}).get("model_stop") or "")
    for f in (wants or []):
        a = _attempt_slot(attempts, f)
        if a.get("terminal"):
            continue
        if stop:
            a["terminal"] = "model_unavailable"
            a["observed"] = a["observed"] or stop[:200]
        elif a["tried"]:
            a["terminal"] = "no_candidate"
        else:
            a["terminal"] = "budget_exhausted"
    return attempts


@runner.register("agent_loop")
async def run_agent_loop_job(job_id: str, st: Any, payload: Dict[str, Any],
                             ) -> Dict[str, Any]:
    """跑一轮 AI 补全：材料从 debug 任务行取，逐字段写事件，调用原文写账本。"""
    from backend.jobs.debug_materials import debug_step_material

    run_dir = run_dir_of(job_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    debug_job_id = str(payload.get("debug_job_id") or "")
    step = str(payload.get("step") or "bookUrl")
    wants: Optional[List[str]] = list(payload.get("fields") or []) or None
    fallback_keyword = str(payload.get("keyword") or "")
    draft_source = payload.get("source")
    if not isinstance(draft_source, dict) or not draft_source:
        raise ValueError("缺少当前草稿源")
    source = draft_source

    debug_job = st.get_job(debug_job_id)
    # 调试任务自己的 payload（cookie / proxy / key）：复核要按**同一次的条件**跑，
    # 否则「复核通过」可能是另一套环境下通过的。
    debug_job_payload: Dict[str, Any] = {}
    _raw_payload = debug_job.get("payload") if isinstance(debug_job, dict) else None
    if isinstance(_raw_payload, str):
        try:
            _parsed = json.loads(_raw_payload)
            debug_job_payload = _parsed if isinstance(_parsed, dict) else {}
        except ValueError:
            debug_job_payload = {}
    # —— **先修、再取材料**：白名单里的握手错误是「页面根本没到手」，修复判据排在
    # 共用件的 404/400 之后就永远到不了（实测 2026-10-30 发发漫画：搜索段死于 TLS
    # 握手，点「AI 补全」只得到一句「这一步没有页面材料」）。
    fixed = await _try_fixable_source(debug_job, step, debug_job_payload,
                                      source=source,
                                      fallback_keyword=fallback_keyword,
                                      run_dir=run_dir)
    if fixed is not None:
        return fixed
    # 材料取法与自报原因都在共用件里（没有任务 / 没有这一步 / 没有页面各说各的）
    _, base_url, result, *_ = debug_step_material(debug_job, debug_job_id, step)
    debug_result = result                 # 复核入参永远是**升级前**的原始结果
    repaired_source: Optional[Dict[str, Any]] = None
    if step == "search":
        from backend.jobs.engine_verify import repair_search_encoding, verify_inputs

        verify_in = verify_inputs(
            source, result, debug_job_payload, fallback_keyword=fallback_keyword)
        repaired = repair_search_encoding(
            source, result, keyword=str(verify_in.get("keyword") or ""),
            timeout=int(payload.get("timeout") or 120),
            cookie=str(payload.get("cookie") or ""),
            proxy=str(payload.get("proxy") or ""))
        if repaired is not None:
            if repaired.status == "applied":
                source = repaired.source or source
                result = repaired.result or result
                debug_result = result
                repaired_source = source
            elif repaired.status in ("rejected", "unverified"):
                raise ValueError("搜索页是编码跳转壳，但 charset 落源未通过：%s"
                                 % repaired.reason)
    # 材料层共用：与生成链同一套「拦截 → 材料事实」判据（不重跑调试结果；渲染升级
    # 由下面的失败驱动探测触发）
    from backend.jobs import stage_pipeline as _pipeline
    from backend.jobs.stage_pipeline import read_material as _read_material

    mat = await _read_material(
        source, str(payload.get("key") or base_url), step,
        int(payload.get("timeout") or 120), job_id, run_dir,
        result=result)
    # 上游产物不成立就不喂模型：复用 quality 的阶段判据（唯一判定源）。
    from core.quality import segment_usable

    site_url = str(source.get("bookSourceUrl") or "")
    site_type = int(source.get("bookSourceType") or 0)
    content_rule = str((source.get("ruleContent") or {}).get("content") or "")
    from core.debug_result import step_of

    if mat.blocked:
        from core.quality import blocked_material_reason

        reason = blocked_material_reason(mat.html) or "拦截页"
        raise ValueError("材料是拦截页（%s）——先过验证再补全" % reason)
    if step != "search" and str(step_of(mat.result, step, {}).get("verdict") or ""):
        step_ok, step_why = segment_usable(
            step, mat.result, site_url, source_type=site_type, rule=content_rule)
        if not step_ok:
            # 静态材料没产出可用结果：允许一次渲染探测，换材料后再判（不外溢重试）。
            rendered_mat = await _pipeline.probe_render(
                mat, result=mat.result, source=source,
                cookie=str(payload.get("cookie") or ""),
                proxy=str(payload.get("proxy") or ""))
            if rendered_mat is not None:
                mat = rendered_mat._replace(source=source)
                step_ok, step_why = segment_usable(
                    step, mat.result, site_url, source_type=site_type, rule=content_rule)
        if not step_ok:
            why = "这一步的材料不可用：%s" % step_why
            if mat.render_unsettled:
                from backend.jobs.debug_materials import unsettled_note

                why += "；%s" % unsettled_note(
                    mat.render_settle_reason, mat.render_settle_idle_ms)
            raise ValueError(why)
    if step == "content" and str(step_of(mat.result, "toc", {}).get("verdict") or ""):
        toc_ok, toc_why = segment_usable(
            "toc", mat.result, site_url, source_type=site_type, rule=content_rule)
        if not toc_ok:
            raise ValueError("目录产物不可用：%s" % toc_why)
    html, base_url, result = mat.html, mat.base_url, mat.result
    material_kind, structured, runtime = mat.kind, mat.structured, mat.runtime
    facts = mat.facts
    page_stats = mat.page_stats if isinstance(mat.page_stats, dict) else None
    rendered, render_unsettled = mat.rendered, mat.render_unsettled
    webview_source: Optional[Dict[str, Any]] = None
    if rendered:
        wants = None                  # 材料换了：字段该按**新**材料重新裁一次
        if not render_unsettled:
            applied = await _verify_and_land_webview(
                source, step, debug_result, debug_job_payload,
                fallback_keyword=fallback_keyword, run_dir=run_dir)
            if applied.status in ("applied", "already"):
                source = applied.source or source
                webview_source = applied.source or source
    if not wants:
        # 整段补全：**按材料事实裁字段**，不把用不上的字段也列给模型。
        # 正文段最典型：DOM 里已有图时 `content` 一条就够，把 `webJs` 也列上
        # 会让模型多写一条用不上的脚本（判据在 `core.autofill.propose_fields`）。
        from core.autofill import propose_fields

        wants = propose_fields(step, material_kind, page_stats,
                               material_verdict=facts.get("verdict") or "") or None

    # 逐字段「尝试记录」：来源就是循环发出的事件，不另存一份（AGENTS #10）
    attempts: Dict[str, Dict[str, Any]] = {
        str(f): _empty_attempt() for f in (wants or [])}

    # 手动 loop 的反馈：上一轮试过、没选中的规则作为负样本带进这一轮。
    # 不带它，第二轮的提示词与第一轮逐字相同（见 core/agent_loop.run_loop docstring）。
    rejected, rejected_note = _rejected_from_prev_job(
        str(payload.get("prev_job_id") or ""), wants, st,
        debug_job_id=debug_job_id, step=step)

    run_events.append_state(
        run_dir, 'ai_call', 'running', step=step,
        debug_job_id=debug_job_id, fields=list(wants or []),
        material_kind=material_kind,
        **({'rejected': [r['rule'] for r in rejected]} if rejected else {}),
        **({'rejected_missing': rejected_note} if rejected_note else {}))
    runner.update_phase(job_id, "starting")

    def on_event(entity: str, to: str, /, **payload: Any) -> None:
        """逐字段的过程事实：写不进去不拦这次运行（同事件账本的纪律）。"""
        run_events.append_state(run_dir, entity, to, **payload)
        _record_attempt(attempts, entity, to, payload)

    def on_llm(record: Dict[str, Any]) -> None:
        """一次模型调用的账：**输入输出原文**（排查「它为什么这么说」只能看这个）。"""
        run_events.append_llm_call(
            run_dir,
            run_events.llm_record(record, step=step, debug_job_id=debug_job_id))

    started = time.monotonic()
    content_outcome = None
    try:
        from backend.jobs.stage_pipeline import StageMaterial as _Stage, plan_stage

        stg = _Stage(
            source=source, url=str(payload.get("key") or base_url), stage=step,
            timeout=int(payload.get("timeout") or 120), job_id=job_id,
            run_dir=run_dir, rejected=rejected, result=result, result2=result,
            html=html, base_url=base_url, kind=material_kind,
            structured=structured, runtime=runtime, facts=facts,
            page_stats=page_stats, blocked="", rendered=rendered,
            render_unsettled=render_unsettled,
            render_settle_reason=mat.render_settle_reason,
            render_settle_idle_ms=mat.render_settle_idle_ms,
        )
        fill = await plan_stage(stg, on_event=on_event, on_llm=on_llm, wants=wants)
        if step == "content":
            # 正文**过引擎闸 + 图片地址探测**（三态）；确定性已验过的用 pre_ok 不重跑引擎
            from backend.jobs.stage_pipeline import verify_content_step

            rows, outcome = await verify_content_step(
                stg, fill.rows, pre_ok=bool(fill.verified),
                out=fill.result if fill.verified else None)
            content_ok = outcome.get("status") in ("usable", "unverifiable")
            fill = fill._replace(rows=rows, verified=bool(content_ok))
            if not content_ok and not fill.reason:
                fill = fill._replace(reason=str(outcome.get("why") or "正文验收不过"))
            content_outcome = outcome
        # 正文闸/派生结果并进尝试记录：失败=shape_wrong，成功按 accepted/pending_engine
        for r in fill.rows:
            f = str(r.get("field") or "")
            if f not in ("content", "webJs"):
                continue
            a = _attempt_slot(attempts, f)
            if r.get("rule"):
                a["terminal"] = "pending_engine" if r.get("pending_engine") else "accepted"
            elif r.get("ai_failed"):
                a["terminal"] = "shape_wrong"
                a["observed"] = a["observed"] or str(r.get("reason") or "")[:200]
        from backend.jobs.stage_pipeline import TERMINAL_STATES, field_states

        out = {"fields": field_states(fill.rows),
               "budget": ({"model_stop": fill.reason} if fill.reason else {}),
               "segment": {},
               "debug_job_id": debug_job_id, "step": step}
        if step == "content" and content_outcome is not None:
            out["content_outcome"] = content_outcome
        _finalize_attempts(attempts, wants, out.get("budget") or {})
        # 终态码只由后端给：字段行有 state 就用它；没行（失败字段）按 terminal 映射。
        states = {str(r.get("field") or ""): str(r.get("state") or "")
                  for r in out["fields"]}
        for name, a in attempts.items():
            a["state"] = (states.get(str(name))
                          or TERMINAL_STATES.get(str(a.get("terminal") or ""), "no_rule"))
        out["attempts"] = attempts
        if payload.get("prev_job_id"):
            out["feedback"] = {"rejected": [r["rule"] for r in rejected],
                               "missing": rejected_note}
    except Exception as e:
        # 失败原因要能走到界面（AGENTS #4）：事件 + 任务行都留一份
        reason = "AI 补全没跑成：%s: %s" % (type(e).__name__, str(e)[:200])
        run_events.append_state(run_dir, 'ai_call', 'failed', reason=reason)
        raise ValueError(reason) from e
    budget = out.get("budget") or {}
    written = sum(1 for r in (out.get("fields") or []) if r.get("rule"))
    cost = round(time.monotonic() - started, 1)
    run_events.append_state(
        run_dir, 'ai_call', 'done', written=written, cost_sec=cost,
        model_calls=int(budget.get("model_calls") or 0),
        rule_tries=int(budget.get("rule_tries") or 0),
        stop=str(budget.get("model_stop") or "")[:200])
    # AI 给出了 content.webJs：Legado 只有 URL 规则带 webView 才会执行这段脚本。
    # 不能只做字符串补选项就交回——用既有复核链验证「产出正文地址的那一步」仍然过，
    # 复核通过才把改后的 source 交给前端；否则保持原源并在事件里说明被拒原因。
    if webview_source is None and fill.needs_webview:
        applied = await _verify_and_land_webview(
            source, step, debug_result, debug_job_payload,
            fallback_keyword=fallback_keyword, run_dir=run_dir)
        if applied.status in ("applied", "already"):
            webview_source = applied.source or source
    if webview_source is None and repaired_source is not None:
        webview_source = repaired_source
    if webview_source is not None:
        # **改后的源必须交回前端**：键名 `source` 与 `/jvm-debug` 的结果体同义
        out["source"] = webview_source
    return out


def _llm_lines(run_dir: pathlib.Path) -> List[str]:
    """读 ``llm.jsonl`` 的原始行（坏行也占号；文件不存在返回空表）。"""
    try:
        return (pathlib.Path(run_dir) / run_events.LLM_NAME).read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return []


def llm_calls(run_dir: pathlib.Path, after: int = 0,
              limit: int = 100) -> Dict[str, Any]:
    """读 ``llm.jsonl`` 的**摘要**列表（不含提示词与输出原文）。

    列表里放全文等于把几百 KB 的提示词塞进每次轮询的响应；原文按 ``seq`` 单取
    （见 :func:`llm_call`）。行号即游标，坏行也占号。
    """
    lines = _llm_lines(run_dir)
    items: List[Dict[str, Any]] = []
    for index, raw in enumerate(lines):
        seq = index + 1
        if seq <= int(after or 0):
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            rec = None
        if not isinstance(rec, dict):
            items.append({"seq": seq, "error": "这一行读不出来"})
            continue
        items.append({
            "seq": seq,
            "ts": rec.get("ts"),
            "step": rec.get("step"),
            "kind": rec.get("kind"),
            "fields": rec.get("fields") or [],
            "llm": rec.get("llm"),
            "model": rec.get("model"),
            "usage": rec.get("usage") or {},
            "prompt_chars": rec.get("prompt_chars") or 0,
            "response_head": str(rec.get("response") or "")[:200],
            "error": rec.get("error") or "",
        })
    truncated = len(items) > limit
    return {"items": items[:limit], "truncated": truncated,
            "cursor": len(lines)}


def llm_call(run_dir: pathlib.Path, seq: int) -> Optional[Dict[str, Any]]:
    """按行号取**一条调用的全文**（system 不在记录里：它在代码里只有一份）。"""
    lines = _llm_lines(run_dir)
    index = int(seq or 0) - 1
    if index < 0 or index >= len(lines):
        return None
    try:
        rec = json.loads(lines[index])
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None
