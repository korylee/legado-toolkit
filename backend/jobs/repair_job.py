# -*- coding: utf-8 -*-
"""修复任务（kind="repair"）：诊断 -> 候选逐个交引擎复核 -> 补丁或明确的缺口。

事件走单本账（`run_events`），实体 "repair"；不落库、不写源，结论是补丁（前端落草稿）。
**只有任务这一条路**：没有同步旁路，工作台提交任务、看事件流、终态取补丁
（`backend/api/rules.py` 只负责提交）。
"""
from __future__ import annotations

import asyncio
import json
import pathlib
from typing import Any, Dict, List

from backend.jobs import run_events, runner
from backend.jobs.engine_verify import (BROWSER_STEP_TIMEOUT, accept_webview,
                                        failed_step_key, verify_inputs, verify_option)
from core.debug_result import page_of, step_of
from core.paths import data_dir, job_run_dir
from core.quality import segment_usable
from core.request_conditions import (AutofixOutcome, FailureEvidence, KIND_BLOCKED,
                                     KIND_DECODE_FAILED, KIND_NEEDS_RENDER, KIND_OK,
                                     SourcePatch, apply_request_options,
                                     candidates_for_gap, classify_failure)

_FIXABLE = (KIND_DECODE_FAILED, KIND_NEEDS_RENDER, KIND_BLOCKED)


def run_dir_of(job_id: str) -> pathlib.Path:
    return job_run_dir("repair", job_id, data_dir())


def _job_json(job: Dict[str, Any], key: str) -> Dict[str, Any]:
    try:
        value = json.loads(job.get(key) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def autofix_stage(
    source: Dict[str, Any],
    stage: str,
    *,
    kind: str,
    charsets=None,
    network=None,
    keyword: str = "",
    toc_url: str = "",
    explore_url: str = "",
    book_url: str = "",
    chapter_url: str = "",
    timeout: int = BROWSER_STEP_TIMEOUT,
    cookie: str = "",
    proxy: str = "",
    runner=None,
    on_attempt=None,
) -> AutofixOutcome:
    """按失败码试候选；返回首个引擎验过的改后源（不写库、不改外部状态）。

    执行层复用 `verify_option`（apply -> 跑复核步 -> accept）；这里只做「按代价排序的
    候选循环」。**`already` 不终止循环**：这一项配好了，下一项仍可能需要配。
    """
    cands = candidates_for_gap(kind, charsets=charsets, network=network)
    if not cands:
        if kind == KIND_BLOCKED:
            return AutofixOutcome(
                "needs_evidence", source, None, [],
                reason="拦截页但没有抓到可用的请求头：先跑一次本机引擎调试取证")
        return AutofixOutcome("none", source, None, [],
                              reason="这一步没有可自动修复的请求条件（%s）" % kind)
    site_url = str(source.get("bookSourceUrl") or "")
    source_type = int(source.get("bookSourceType") or 0)
    run_target = None
    if any(c.scope == "source" for c in cands):
        run_step, key, why = failed_step_key(
            stage, keyword=keyword, toc_url=toc_url, explore_url=explore_url,
            book_url=book_url, chapter_url=chapter_url)
        if why:
            return AutofixOutcome("needs_evidence", source, None, [], reason=why)
        run_target = (run_step, key)
    attempts: List[Dict[str, Any]] = []
    for cand in cands:
        def accept(got: Dict[str, Any], run_step: str, step: str, _cand=cand):
            if _cand.scope == "source":
                # verify_option 已要求失败那一步 verdict=pass——那就是验收
                return True, ""
            if "webView" in _cand.options:
                return accept_webview(got, run_step, step)
            return segment_usable(run_step, got, site_url, source_type=source_type)

        def apply(src: Dict[str, Any], _cand=cand) -> Dict[str, Any]:
            return apply_request_options(src, stage, _cand.options, scope=_cand.scope)

        outcome = verify_option(
            source, stage, apply=apply, accept=accept, keyword=keyword,
            toc_url=toc_url, explore_url=explore_url, timeout=int(timeout),
            cookie=str(cookie or ""), proxy=proxy, runner=runner,
            run_target=run_target if cand.scope == "source" else None)
        attempts.append({"options": dict(cand.options), "scope": cand.scope,
                         "status": outcome.status,
                         "ok": outcome.status in ("applied", "already"),
                         "reason": str(outcome.reason or "")})
        if on_attempt is not None:
            on_attempt(dict(attempts[-1]))
        if outcome.status == "applied":
            # 契约：复核通过必须带落点；没有 path 的空补丁会让界面以为已修复
            # （写不了任何字段），宁可把任务判失败。
            if not outcome.path:
                raise RuntimeError("引擎复核通过但没有补丁路径：%r"
                                   % (dict(cand.options),))
            patches = [SourcePatch(outcome.path, outcome.before, outcome.after)]
            return AutofixOutcome("applied", outcome.source, cand, attempts,
                                  path=outcome.path, before=outcome.before,
                                  after=outcome.after, patches=patches)
        # already：这一项已配好；继续下一项（配好的条件不妨碍别的条件缺失）
    if attempts and all(a["status"] == "already" for a in attempts):
        return AutofixOutcome("already", source, None, attempts,
                              reason="这些请求条件已经配置")
    reason = next((str(a.get("reason") or "") for a in reversed(attempts)
                   if a.get("reason")), "")
    if not reason:
        reason = "候选都没有通过引擎复核"
    return AutofixOutcome("none", source, None, attempts, reason=reason)


@runner.register("repair")
async def run_repair_job(job_id: str, st: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    run_dir = run_dir_of(job_id)
    # 事件账本要落在任务运行目录里；这里不建目录，`append_record` 的 OSError 会把账静默吞掉。
    run_dir.mkdir(parents=True, exist_ok=True)
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    stage = str(payload.get("stage") or "")

    def fail(reason: str) -> Dict[str, Any]:
        run_events.append_state(run_dir, "repair", "failed", reason=reason)
        return {"status": "failed", "reason": reason, "patches": []}

    if not source or not stage:
        return fail("缺 source 或 stage")
    job = st.get_job(str(payload.get("debug_job_id") or ""))
    if not isinstance(job, dict):
        return fail("没有这个调试任务")

    result = _job_json(job, "result_json")
    debug_payload = _job_json(job, "payload_json")
    row = step_of(result, stage, {}) or {}
    page = page_of(result, row) or {}
    _gap, kind, evidence = classify_failure(FailureEvidence(
        step=row, page_layer=page.get("page_layer"),
        material_kind=str(page.get("material_kind") or ""),
        page_error=str(page.get("error") or ""),
        rendered=(page.get("rendered")
                  if isinstance(page.get("rendered"), bool) else None),
        render_reason=str(page.get("render_reason") or ""),
        step_name=stage))
    run_events.append_state(run_dir, "repair", "diagnosed",
                            stage=stage, kind=kind, evidence=evidence)

    if kind not in _FIXABLE:
        if kind == KIND_OK:
            reason = "这一步已经通过，不需要修复"
        else:
            reason = "这一步没有可自动修复的请求条件（%s）" % kind
            detail = evidence.get("detail") or evidence.get("fact")
            if detail:
                reason += "：" + str(detail)
        run_events.append_state(run_dir, "repair", "done", applied=False, reason=reason)
        return {"status": "none", "kind": kind, "reason": reason, "patches": []}

    # 复核条件从**同一个调试任务**取：没有显式载荷时用任务自己的 cookie / proxy / timeout。
    verify = verify_inputs(source, result, debug_payload,
                           fallback_keyword=str(payload.get("keyword") or ""))
    network = result.get("network") if isinstance(result.get("network"), list) else None

    def on_attempt(attempt: Dict[str, Any]) -> None:
        run_events.append_state(run_dir, "repair", "candidate", **attempt)

    # 复核是同步的引擎调用（分钟级）：放到线程里，别把任务事件循环按住。
    out = await asyncio.to_thread(
        autofix_stage,
        source, stage, kind=kind, network=network,
        keyword=verify["keyword"], toc_url=verify["toc_url"],
        explore_url=verify["explore_url"], book_url=verify["book_url"],
        chapter_url=verify["chapter_url"],
        timeout=int(payload.get("timeout") or debug_payload.get("timeout")
                    or BROWSER_STEP_TIMEOUT),
        cookie=str(payload.get("cookie") or debug_payload.get("cookie") or ""),
        proxy=str(payload.get("proxy") or debug_payload.get("proxy") or ""),
        on_attempt=on_attempt)

    patches: List[Dict[str, str]] = [
        {"path": p.path, "before": p.before, "after": p.after} for p in out.patches]
    if out.status == "applied":
        run_events.append_state(run_dir, "repair", "done", applied=True, patches=patches)
    elif out.status == "needs_evidence":
        run_events.append_state(run_dir, "repair", "needs_evidence", reason=out.reason)
    else:
        run_events.append_state(run_dir, "repair", "done", applied=False,
                                reason=out.reason)
    return {"status": out.status, "kind": kind,
            "candidate": dict(out.candidate.options) if out.candidate else None,
            "patches": patches, "reason": out.reason, "attempts": out.attempts}
