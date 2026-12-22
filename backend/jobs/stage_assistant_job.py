# -*- coding: utf-8 -*-
"""阶段助手（``kind="stage_assistant"``）：AI 补全的唯一任务入口。

只用一条链路：按显式字段透传（空 = 本段全部可补字段）→ 材料 → 补全 → 落规则 →
引擎复跑验收。规则脚本执行报错不再由 AI 修脚本（由用户在规则表单手动处理）。
对调用方只有一个契约：

    {source, stage, debug_job_id}  →  {ok, stage, reason, source?, changes[], fields[],
                                       attempts, budget, content_outcome?, header_apply?}

字段范围由调用方显式传入的 ``fields`` 决定：给了就只改这些字段，未选字段保持原值；
不填/空则补全本段全部可补字段。所有路径都落到
``stage_runner.run_stage``，以引擎复跑 + 字段验收/``segment_usable`` 作为唯一验收。

进度用统一的 ``assistant.phase`` 事件（实体 ``assistant``，状态 running/done/failed，
data.code 是阶段码，文案在消费侧）；逐字段的 ai_call / candidate 事件与 llm.jsonl
模型调用账继续保留给明细与排障。
"""
from __future__ import annotations

import json
import pathlib
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi.concurrency import run_in_threadpool

from backend.jobs import run_events, runner, stage_pipeline, stage_runner
from backend.jobs.generate_source_job import STAGES as _GEN_STAGES
from core.debug_result import page_of, step_of
from core.paths import data_dir, job_run_dir
from core.source_diff import diff_source_changes

STAGES: Tuple[str, ...] = tuple(row[0] for row in _GEN_STAGES)


def run_dir_of(job_id: str) -> pathlib.Path:
    """这个任务的运行目录（``runs/assistant-<job_id>``）。"""
    return job_run_dir("assistant", job_id, data_dir())


def _json_obj(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


# ------------------------------------------------------------------ 材料缺失时的确定性修复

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
    """把「这一步要渲染」落成源上的改动，并按同一次调试的条件复核。"""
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
        debug_result: Any, step: str, debug_job_payload: Dict[str, Any],
        *, source: Dict[str, Any], fallback_keyword: str,
        run_dir: pathlib.Path) -> Optional[Dict[str, Any]]:
    """没有页面材料、但这一步标了 `fixable`：给产出这页地址的 URL 规则加渲染声明并复核。"""
    probe: Dict[str, Any] = debug_result if isinstance(debug_result, dict) else {}
    probe_row = step_of(probe, step, {})
    probe_page = page_of(probe, probe_row)
    if str((probe_page or {}).get("html") or "").strip():
        return None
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


# ------------------------------------------------------------------ 起跑地址

def _resolve_start(
    stage: str,
    source: Dict[str, Any],
    url: str,
    keyword: str,
    debug_result: Dict[str, Any],
    debug_payload: Dict[str, Any],
) -> Tuple[str, str, str, str]:
    """返回 ``(起跑 key, 关键词, 复核用 toc_url, 复核用 explore_url)``。"""
    from backend.jobs.engine_verify import verify_inputs
    from core.debug_keys import build_key, is_content_key

    inputs: Dict[str, str] = {
        "keyword": str(keyword or ""),
        "toc_url": "",
        "explore_url": str(source.get("exploreUrl") or ""),
        "book_url": "",
        "chapter_url": "",
    }
    if debug_result:
        got = verify_inputs(source, debug_result, debug_payload,
                            fallback_keyword=keyword)
        inputs.update({str(k): str(v or "") for k, v in got.items()})
    kw = str(keyword or inputs.get("keyword") or "").strip()
    site = str(source.get("bookSourceUrl") or "")
    search_url = str((step_of(debug_result or {}, "search", {}) or {}).get("url") or "")
    book_url = str((step_of(debug_result or {}, "bookUrl", {}) or {}).get("url") or "")
    toc_page_url = str((step_of(debug_result or {}, "toc", {}) or {}).get("url") or "")
    chapter_url = str((step_of(debug_result or {}, "content", {}) or {}).get("url") or "")

    def _relative(raw_url: str, base: str, what: str) -> str:
        text = str(raw_url or "").strip()
        if text.lower().startswith(("http://", "https://")):
            return text
        base_text = str(base or "").strip()
        if not base_text:
            raise ValueError(
                "%s是相对地址，但当前没有可用的页面地址作基准："
                "请提供绝对 url，或带上本次调试结果" % what)
        return stage_runner._abs_url(text, base_text)

    if stage == "search":
        if not kw:
            raise ValueError("缺少搜索关键词，无法生成搜索段")
        start = kw
    elif stage == "bookUrl":
        raw = url.strip() or str(inputs.get("book_url") or "") or book_url
        if not raw:
            raise ValueError("详情段缺少起跑地址：需要本次调试的结果，或显式提供 url")
        start = _relative(raw, search_url or site, "详情段地址")
    elif stage == "toc":
        raw = url.strip() or str(inputs.get("toc_url") or "") or toc_page_url
        if not raw:
            raise ValueError("目录段缺少起跑地址：需要本次调试的结果，或显式提供 url")
        start = _relative(raw, book_url or search_url or site, "目录段地址")
    elif stage == "content":
        content_base = str(inputs.get("toc_url") or "") or toc_page_url or book_url
        raw = url.strip()
        if raw:
            start = raw if is_content_key(raw) else build_key(
                "content", _relative(raw, content_base, "正文段地址"))
        else:
            raw = str(inputs.get("chapter_url") or "") or chapter_url
            if not raw:
                raise ValueError("正文段缺少起跑地址：需要本次调试的结果，或显式提供 url")
            start = build_key(
                "content", _relative(raw, content_base, "正文段地址"))
    else:
        raise ValueError("未知的段名：%s" % (stage or "（空）"))

    toc_ctx = str(inputs.get("toc_url") or "")
    if not toc_ctx and stage == "toc":
        toc_ctx = start
    explore_ctx = str(inputs.get("explore_url") or source.get("exploreUrl") or "")
    return start, kw, toc_ctx, explore_ctx


# ------------------------------------------------------------------ 尝试记录 / 负样本

_REJECTED_LIMIT = 8


def _empty_attempt() -> Dict[str, Any]:
    return {"tried": [], "observed": "", "terminal": ""}


def _attempt_slot(attempts: Dict[str, Dict[str, Any]], field: Any) -> Dict[str, Any]:
    return attempts.setdefault(str(field), _empty_attempt())


def _rejected_from_prev_job(prev_job_id: str, fields: Optional[List[str]],
                            store: Any, *, debug_job_id: str = "", stage: str = ""
                            ) -> Tuple[List[Dict[str, Any]], str]:
    """上一轮的尝试记录 → 本轮负样本。返回 (负样本, 原因码)。"""
    if not prev_job_id:
        return [], ""
    prev = store.get_job(prev_job_id) if hasattr(store, "get_job") else None
    if not isinstance(prev, dict) or str(prev.get("kind") or "") != "stage_assistant":
        return [], "not_stage_assistant"
    try:
        result = json.loads(prev.get("result_json") or "{}")
    except (TypeError, ValueError):
        return [], "no_attempts"
    if not isinstance(result, dict):
        return [], "no_attempts"
    if (str(result.get("debug_job_id") or "") != str(debug_job_id or "")
            or str(result.get("stage") or "") != str(stage or "")):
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
                continue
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
    """把逐字段事件折成机器可读的尝试记录（数据源就是事件账本）。"""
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
    elif entity == "candidate" and to == "derived" and field:
        _attempt_slot(attempts, field)["terminal"] = "accepted"
    elif entity == "ai_call" and to == "failed":
        reason = str(data.get("reason") or "")[:200]
        if field:
            a = _attempt_slot(attempts, field)
            a["observed"] = a["observed"] or reason
            a["terminal"] = a["terminal"] or "no_candidate"
        else:
            for f in (data.get("fields") or []):
                a = _attempt_slot(attempts, f)
                a["terminal"] = a["terminal"] or "model_unavailable"
                a["observed"] = a["observed"] or reason


def _finalize_attempts(attempts: Dict[str, Dict[str, Any]], wants: Any,
                       budget: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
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


def _attempts_from_events(run_dir: pathlib.Path, fields: List[Dict[str, Any]],
                          wants: Optional[List[str]], budget: Dict[str, Any]
                          ) -> Dict[str, Dict[str, Any]]:
    attempts: Dict[str, Dict[str, Any]] = {}
    for row in fields or []:
        _attempt_slot(attempts, row.get("field"))
    for f in (wants or []):
        _attempt_slot(attempts, f)
    events_path = pathlib.Path(run_dir) / run_events.EVENTS_NAME
    try:
        lines = events_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        data = dict(rec.get("data") or {})
        if rec.get("field"):
            data.setdefault("field", rec.get("field"))
        if rec.get("reason_code"):
            data.setdefault("reason_code", rec.get("reason_code"))
        _record_attempt(attempts, str(rec.get("entity") or ""),
                        str(rec.get("to") or ""), data)
    want_names = list(wants or []) or [str(r.get("field") or "") for r in fields or []
                                       if r.get("field")]
    _finalize_attempts(attempts, want_names, budget)
    states = {str(r.get("field") or ""): str(r.get("state") or "")
              for r in fields or []}
    for name, a in attempts.items():
        if name in states and states[name]:
            a["state"] = states[name]
        else:
            a["state"] = stage_pipeline.TERMINAL_STATES.get(
                str(a.get("terminal") or ""), "no_rule")
    return attempts


# ------------------------------------------------------------------ job

async def run_assistant_stage(
        job_id: str, st: Any, source: Any, stage: str,
        run_dir: pathlib.Path, *,
        debug_job_id: str = "",
        url: str = "", keyword: str = "", timeout: int = 120,
        fields: Optional[List[str]] = None, prev_job_id: str = "",
) -> Dict[str, Any]:
    """阶段助手：材料上下文 → 补全 → 落规则 → 引擎复跑验收 → 统一结果体。"""
    from backend.jobs.debug_materials import debug_step_material
    from core.build import seed_source_shell

    run_dir.mkdir(parents=True, exist_ok=True)
    if not isinstance(source, dict) or not source:
        raise ValueError("缺少当前草稿源")
    source = seed_source_shell(source)
    stage = str(stage or "").strip()
    if stage not in STAGES:
        raise ValueError("未知的段名：%s" % (stage or "（空）"))
    debug_job_id = str(debug_job_id or "")
    keyword = str(keyword or "")
    url = str(url or "").strip()
    timeout = int(timeout or 120)
    prev_job_id = str(prev_job_id or "")

    debug_job = (st.get_job(debug_job_id)
                 if debug_job_id and hasattr(st, "get_job") else None)
    debug_payload = _json_obj(debug_job.get("payload")) if isinstance(debug_job, dict) else {}
    debug_result_data: Dict[str, Any] = {}
    if isinstance(debug_job, dict):
        try:
            parsed = json.loads(debug_job.get("result_json") or "{}")
        except ValueError:
            parsed = {}
        debug_result_data = parsed if isinstance(parsed, dict) else {}
    cookie = str(debug_payload.get("cookie") or "")
    proxy = str(debug_payload.get("proxy") or "")

    started = time.monotonic()
    runner.update_phase(job_id, "assisting")
    run_events.append_state(run_dir, 'assistant', 'running', stage=stage,
                            code='starting')

    def _finish(out: Dict[str, Any]) -> Dict[str, Any]:
        cost = round(time.monotonic() - started, 1)
        run_events.append_state(
            run_dir, 'assistant', 'done' if out.get("ok") else 'failed',
            stage=stage, ok=bool(out.get("ok")), cost_sec=cost,
            reason=str(out.get("reason") or "")[:200],
            fields=len(out.get("fields") or []))
        out.setdefault("changes", [])
        out.setdefault("fields", [])
        out.setdefault("attempts", {})
        out.setdefault("budget", {})
        out["stage"] = stage
        out["debug_job_id"] = debug_job_id
        return out

    from core.autofill import resolve_field_scope

    try:
        wants = resolve_field_scope(stage, fields or [])
    except ValueError as exc:
        return _finish({"ok": False, "reason": str(exc)})
    fill_all = wants is None

    fixed = await _try_fixable_source(
        debug_result_data, stage, debug_payload, source=source,
        fallback_keyword=keyword, run_dir=run_dir)
    if fixed is not None:
        return _finish({
            "ok": True, "reason": "", "source": fixed["source"],
            "changes": diff_source_changes(source, fixed["source"]),
            "fields": [], "fixed": True,
        })

    step_row = step_of(debug_result_data, stage, {})
    if debug_job_id and (not isinstance(debug_job, dict)
                         or not isinstance(step_row, dict) or not step_row):
        # 任务/步骤引用本身不成立：沿用共用件的 404 原因；「没页面」不在这里挡。
        debug_step_material(debug_job, debug_job_id, stage)
    page_row = page_of(debug_result_data, step_row) if step_row else None
    has_page = bool(str((page_row or {}).get("html") or "").strip())
    initial_result = debug_result_data if has_page else None

    try:
        start, kw, toc_ctx, explore_ctx = _resolve_start(
            stage, source, url, keyword, debug_result_data, debug_payload)
    except ValueError as exc:
        return _finish({"ok": False, "reason": str(exc)})

    rejected, rejected_note = _rejected_from_prev_job(
        prev_job_id, wants, st, debug_job_id=debug_job_id, stage=stage)

    def on_phase(code: str, **data: Any) -> None:
        run_events.append_state(run_dir, 'assistant', 'running', stage=stage,
                                code=code, **data)

    def on_llm(record: Dict[str, Any]) -> None:
        run_events.append_llm_call(
            run_dir,
            run_events.llm_record(record, step=stage, debug_job_id=debug_job_id))

    result = await stage_runner.run_stage(
        source, stage, start, timeout=timeout, job_id=job_id, run_dir=run_dir,
        keyword=kw, fill_all=fill_all,
        toc_url=toc_ctx, explore_url=explore_ctx,
        cookie=cookie, proxy=proxy,
        initial_result=initial_result,
        rejected=rejected or None,
        wants=wants,
        on_phase=on_phase,
        on_llm=on_llm)

    budget = dict(result.budget or {})
    fields_out = list(result.fields or [])
    attempts = _attempts_from_events(
        run_dir, fields_out,
        wants or [str(f.get("field") or "") for f in fields_out if f.get("field")],
        budget)
    out: Dict[str, Any] = {
        "ok": bool(result.ok),
        "reason": str(result.reason or ""),
        "fields": fields_out,
        "attempts": attempts,
        "budget": budget,
    }
    if result.ok:
        out["source"] = result.source
        out["changes"] = diff_source_changes(source, result.source)
    if result.provisional:
        out["provisional"] = True
    if result.content_outcome is not None:
        out["content_outcome"] = result.content_outcome
    if result.header_apply is not None:
        out["header_apply"] = result.header_apply
    if prev_job_id:
        out["feedback"] = {"rejected": [r["rule"] for r in rejected],
                           "missing": rejected_note}

    written = sum(1 for r in fields_out if str(r.get("rule") or "").strip())
    run_events.append_state(
        run_dir, 'ai_call', 'done', stage=stage,
        written=written, cost_sec=round(time.monotonic() - started, 1),
        model_calls=int(budget.get("model_calls") or 0),
        rule_tries=int(budget.get("rule_tries") or 0),
        stop=str(budget.get("model_stop") or "")[:200])
    return _finish(out)


@runner.register("stage_assistant")
async def run_stage_assistant_job(job_id: str, st: Any,
                                  payload: Dict[str, Any]) -> Dict[str, Any]:
    """阶段助手：材料/脚本上下文 → 生成或修复 → 落规则 → 引擎复跑验收 → 返回统一结果体。"""
    run_dir = run_dir_of(job_id)
    fields = [str(f) for f in (payload.get("fields") or []) if str(f or "").strip()]
    return await run_assistant_stage(
        job_id, st, payload.get("source"), str(payload.get("stage") or ""),
        run_dir,
        debug_job_id=str(payload.get("debug_job_id") or ""),
        url=str(payload.get("url") or ""),
        keyword=str(payload.get("keyword") or ""),
        timeout=int(payload.get("timeout") or 120),
        fields=fields,
        prev_job_id=str(payload.get("prev_job_id") or ""))


# ------------------------------------------------------------------ 模型调用账

def _llm_lines(run_dir: pathlib.Path) -> List[str]:
    try:
        return (pathlib.Path(run_dir) / run_events.LLM_NAME).read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return []


def llm_calls(run_dir: pathlib.Path, after: int = 0,
              limit: int = 100) -> Dict[str, Any]:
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
    lines = _llm_lines(run_dir)
    index = int(seq or 0) - 1
    if index < 0 or index >= len(lines):
        return None
    try:
        rec = json.loads(lines[index])
    except ValueError:
        return None
    if not isinstance(rec, dict):
        return None
    return {
        "seq": int(seq),
        "step": rec.get("step"),
        "debug_job_id": rec.get("debug_job_id"),
        "kind": rec.get("kind"),
        "fields": rec.get("fields") or [],
        "model": rec.get("model"),
        "prompt": rec.get("prompt") or "",
        "response": rec.get("response") or "",
        "error": rec.get("error") or "",
    }
