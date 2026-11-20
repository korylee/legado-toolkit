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
from typing import Any, Dict, List, Optional

from backend.jobs import run_events, runner
from fastapi.concurrency import run_in_threadpool
from core.debug_result import page_of, step_of
from core.paths import data_dir, job_run_dir


def run_dir_of(job_id: str) -> pathlib.Path:
    """这个任务的运行目录（**约定**：``runs/agent-<job_id>``，同调试那套按任务号现算）。"""
    return job_run_dir("agent", job_id, data_dir())


def _apply_and_verify_webview(source: Dict[str, Any], step: str, *,
                              keyword: str, toc_url: str, explore_url: str,
                              cookie: str,
                              proxy: str) -> Dict[str, Any]:
    """落 webView + 复核产出该地址的那一步。**实现只有一份**在
    ``debug_materials.apply_and_verify`（端点与 AI 链共用）；这里保留这个名字，
    是因为 AI 链的事件包装与测试按它 mock/计数。"""
    from backend.jobs import debug_materials

    return debug_materials.apply_and_verify(
        source, step, keyword=keyword, toc_url=toc_url, explore_url=explore_url,
        cookie=cookie, proxy=proxy)


async def _verify_and_apply_webview(
        source: Dict[str, Any], step: str, debug_result: Dict[str, Any],
        debug_job_payload: Dict[str, Any], *, fallback_keyword: str,
        run_dir: pathlib.Path) -> Dict[str, Any]:
    """把「这一步要渲染」落成源上的改动，并按**同一次调试的条件**复核。

    ``debug_result`` 必须是**这一轮的原始调试结果**：渲染升级会把材料换成渲染那一次的
    结果，而那种单步结果里往往没有目录步，复核就得多跑一整条链。
    通过 / 被拒 / 跳过三种结果各写一条事件——判据只在这一处，别处不要再判一遍。
    """
    from backend.jobs import debug_materials

    verify_in = debug_materials.verify_inputs(source, debug_result, debug_job_payload,
                                              fallback_keyword=fallback_keyword)
    applied = await run_in_threadpool(
        _apply_and_verify_webview, source, step,
        keyword=verify_in["keyword"], toc_url=verify_in["toc_url"],
        explore_url=verify_in["explore_url"],
        cookie=str(debug_job_payload.get("cookie") or ""),
        proxy=str(debug_job_payload.get("proxy") or ""))
    if applied.get("ok"):
        run_events.append_state(run_dir, 'material', 'webview_applied', step=step, path=applied["path"], before=applied["before"][:200], after=applied["after"][:200])
    elif applied.get("path"):
        run_events.append_state(run_dir, 'material', 'webview_rejected', step=step, path=applied["path"], reason=str(applied.get("reason") or "")[:200])
    else:
        run_events.append_state(run_dir, 'material', 'webview_skipped', step=step, reason=str(applied.get("reason") or "")[:200])
    return applied


async def _try_fixable_source(
        debug_job: Any, step: str, debug_job_payload: Dict[str, Any],
        *, fallback_keyword: str,
        run_dir: pathlib.Path) -> Optional[Dict[str, Any]]:
    """没有页面材料、但这一步标了 `fixable`：给产出这页地址的 URL 规则加渲染声明并复核。

    旧任务没有这个键 = 不可修，天然退化。**不调模型**：这一趟不需要猜。
    复核通过返回可直接当任务结果的那份 dict（前端整份回填）；否则 ``None``，
    让主函数照旧落到「这一步没有页面材料」——界面看到缺材料 + 被拒事件，不是假成功。
    """
    from backend.jobs.debug_materials import job_source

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
    fixed = await _verify_and_apply_webview(
        job_source(debug_job), step, probe, debug_job_payload,
        fallback_keyword=fallback_keyword, run_dir=run_dir)
    if not fixed.get("ok"):
        return None
    return {"step": step, "fixed": True, "path": fixed["path"],
            "before": fixed["before"], "after": fixed["after"],
            "source": fixed["source"], "fields": []}


@runner.register("agent_loop")
async def run_agent_loop_job(job_id: str, st: Any, payload: Dict[str, Any],
                             ) -> Dict[str, Any]:
    """跑一轮 AI 补全：材料从 debug 任务行取，逐字段写事件，调用原文写账本。"""
    from backend.jobs.debug_materials import debug_step_material, job_source

    run_dir = run_dir_of(job_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    debug_job_id = str(payload.get("debug_job_id") or "")
    step = str(payload.get("step") or "bookUrl")
    wants: Optional[List[str]] = list(payload.get("fields") or []) or None
    fallback_keyword = str(payload.get("keyword") or "")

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
                                      fallback_keyword=fallback_keyword,
                                      run_dir=run_dir)
    if fixed is not None:
        return fixed
    # 材料取法与自报原因都在共用件里（没有任务 / 没有这一步 / 没有页面各说各的）
    html, base_url, result, material_kind, structured, runtime = (
        debug_step_material(debug_job, debug_job_id, step))
    debug_result = result                 # 复核入参永远是**升级前**的原始结果
    source = job_source(debug_job)
    # 材料层共用：与生成链同一套「拦截 → 渲染升级 → 事实」判据（不重跑调试结果）
    from backend.jobs.stage_pipeline import read_material as _read_material

    st = await _read_material(
        source, str(payload.get("key") or base_url), step,
        int(payload.get("timeout") or 120), job_id, run_dir,
        result=result, cookie=str(payload.get("cookie") or ""),
        proxy=str(payload.get("proxy") or ""))
    html, base_url, result = st.html, st.base_url, st.result
    material_kind, structured, runtime = st.kind, st.structured, st.runtime
    facts = st.facts
    page_stats = st.page_stats if isinstance(st.page_stats, dict) else None
    rendered, render_unsettled = st.rendered, st.render_unsettled
    webview_source: Optional[Dict[str, Any]] = None
    if st.blocked:
        from core.quality import blocked_material_reason

        reason = blocked_material_reason(html) or "拦截页"
        raise ValueError("材料是拦截页（%s）——先过验证再补全" % reason)
    if rendered:
        wants = None                  # 材料换了：字段该按**新**材料重新裁一次
        if not render_unsettled:
            applied = await _verify_and_apply_webview(
                source, step, debug_result, debug_job_payload,
                fallback_keyword=fallback_keyword, run_dir=run_dir)
            if applied.get("ok"):
                source = applied["source"]
                webview_source = applied["source"]
    if not wants:
        # 整段补全：**按材料事实裁字段**，不把用不上的字段也列给模型。
        # 正文段最典型：DOM 里已有图时 `content` 一条就够，把 `webJs` 也列上
        # 会让模型多写一条用不上的脚本（判据在 `core.autofill.propose_fields`）。
        from core.autofill import propose_fields

        wants = propose_fields(step, material_kind, page_stats,
                               material_verdict=facts.get("verdict") or "") or None

    run_events.append_state(run_dir, 'ai_call', 'running', step=step, debug_job_id=debug_job_id, fields=list(wants or []), material_kind=material_kind)
    runner.update_phase(job_id, "starting")

    def on_event(entity: str, to: str, /, **payload: Any) -> None:
        """逐字段的过程事实：写不进去不拦这次运行（同事件账本的纪律）。"""
        run_events.append_state(run_dir, entity, to, **payload)

    def on_llm(record: Dict[str, Any]) -> None:
        """一次模型调用的账：**输入输出原文**（排查「它为什么这么说」只能看这个）。"""
        run_events.append_llm_call(
            run_dir,
            run_events.llm_record(record, step=step, debug_job_id=debug_job_id))

    started = time.monotonic()
    try:
        from backend.jobs.stage_pipeline import StageMaterial as _Stage, plan_stage

        stg = _Stage(
            source=source, url=str(payload.get("key") or base_url), stage=step,
            timeout=int(payload.get("timeout") or 120), job_id=job_id,
            run_dir=run_dir, rejected=None, result=result, result2=result,
            html=html, base_url=base_url, kind=material_kind,
            structured=structured, runtime=runtime, facts=facts,
            page_stats=page_stats, blocked="", rendered=rendered,
        )
        fill = await plan_stage(stg, on_event=on_event, on_llm=on_llm, wants=wants)
        out = {"fields": fill.rows,
               "budget": ({"model_stop": fill.reason} if fill.reason else {}),
               "segment": {}}
    except Exception as e:
        # 失败原因要能走到界面（AGENTS #4）：事件 + 任务行都留一份
        reason = "AI 补全没跑成：%s: %s" % (type(e).__name__, str(e)[:200])
        run_events.append_state(run_dir, 'ai_call', 'failed', reason=reason)
        raise ValueError(reason) from e
    budget = out.get("budget") or {}
    written = sum(1 for r in (out.get("fields") or []) if r.get("rule"))
    cost = round(time.monotonic() - started, 1)
    run_events.append_state(run_dir, 'ai_call', 'done', written=written, cost_sec=cost, model_calls=int(budget.get("model_calls") or 0), rule_tries=int(budget.get("rule_tries") or 0), stop=str(budget.get("model_stop") or "")[:200])
    # AI 给出了 content.webJs：Legado 只有 URL 规则带 webView 才会执行这段脚本。
    # 不能只做字符串补选项就交回——用既有复核链验证「产出正文地址的那一步」仍然过，
    # 复核通过才把改后的 source 交给前端；否则保持原源并在事件里说明被拒原因。
    if webview_source is None and fill.needs_webview:
        applied = await _verify_and_apply_webview(
            source, step, debug_result, debug_job_payload,
            fallback_keyword=fallback_keyword, run_dir=run_dir)
        if applied.get("ok"):
            webview_source = applied["source"]
    if webview_source is not None:
        # **改后的源必须交回前端**：键名 `source` 与 `/jvm-debug` 的结果体同义
        out["source"] = webview_source
    return out


def llm_calls(run_dir: pathlib.Path, after: int = 0,
              limit: int = 100) -> Dict[str, Any]:
    """读 ``llm.jsonl`` 的**摘要**列表（不含提示词与输出原文）。

    列表里放全文等于把几百 KB 的提示词塞进每次轮询的响应；原文按 ``seq`` 单取
    （见 :func:`llm_call`）。行号即游标，坏行也占号。
    """
    path = pathlib.Path(run_dir) / run_events.LLM_NAME
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {"items": [], "truncated": False, "cursor": 0}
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
    path = pathlib.Path(run_dir) / run_events.LLM_NAME
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    index = int(seq or 0) - 1
    if index < 0 or index >= len(lines):
        return None
    try:
        rec = json.loads(lines[index])
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None
