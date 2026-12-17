# -*- coding: utf-8 -*-
"""AI 补全的整段模式（``kind="regenerate_stage"``）：以当前草稿源为种子只重跑某一段。

阶段执行与生成链共用 `backend.jobs.stage_runner.run_stage`：材料 → 补全 → 落规则 →
引擎复跑验收 → webView/请求头落源。这里只负责确定这一段的起跑地址（来自本次调试的
结果或显式地址）、继承调试任务的 cookie/proxy 条件，并返回通过验收后的源；**不改数据库**。
"""
from __future__ import annotations

import pathlib
from typing import Any, Dict, Tuple

from backend.jobs import run_events, runner
from backend.jobs.generate_source_job import STAGES as _GEN_STAGES
from backend.jobs.stage_runner import (
    _abs_url,
    prepare_engine,
    run_stage,
)
from core.debug_result import step_of
from core.paths import data_dir, job_run_dir

STAGES: Tuple[str, ...] = tuple(row[0] for row in _GEN_STAGES)


def run_dir_of(job_id: str) -> pathlib.Path:
    """这个任务的运行目录（``runs/regenerate-<job_id>``）。"""
    return job_run_dir("regenerate", job_id, data_dir())


def _json_obj(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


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
        return _abs_url(text, base_text)

    if stage == "search":
        if not kw:
            raise ValueError("缺少搜索关键词，无法重新生成搜索段")
        start = kw
    elif stage == "bookUrl":
        raw = (url.strip() or str(inputs.get("book_url") or "")
               or book_url)
        if not raw:
            raise ValueError("详情段缺少起跑地址：需要本次调试的结果，或显式提供 url")
        start = _relative(raw, search_url or site, "详情段地址")
    elif stage == "toc":
        raw = (url.strip() or str(inputs.get("toc_url") or "")
               or toc_page_url)
        if not raw:
            raise ValueError("目录段缺少起跑地址：需要本次调试的结果，或显式提供 url")
        start = _relative(raw, book_url or search_url or site, "目录段地址")
    elif stage == "content":
        content_base = (str(inputs.get("toc_url") or "") or toc_page_url
                        or book_url)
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


@runner.register("regenerate_stage")
async def run_regenerate_stage_job(job_id: str, st: Any,
                                   payload: Dict[str, Any]) -> Dict[str, Any]:
    """只重新生成 ``stage`` 指定的一段；返回通过引擎复跑验收后的草稿源。"""
    run_dir = run_dir_of(job_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    raw_source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    from core.build import seed_source_shell

    source = seed_source_shell(raw_source) if raw_source else {}
    stage = str(payload.get("stage") or "").strip()
    timeout = int(payload.get("timeout") or 120)
    replace_existing = bool(payload.get("replace_existing", True))
    keyword = str(payload.get("keyword") or "").strip()
    url = str(payload.get("url") or "").strip()

    def _job(to: str, **data: Any) -> None:
        run_events.append_state(run_dir, 'job', to, stage_name=stage, **data)

    def _early_fail(reason: str) -> Dict[str, Any]:
        text = str(reason or "")
        _job('failed', passed=False, stop=text[:200])
        if stage in STAGES:
            run_events.append_state(run_dir, 'stage', 'failed', stage=stage,
                                    reason=text[:300], fields=0,
                                    unverified=False, fail_codes=[])
        return {"ok": False, "stage": stage, "reason": text, "fields": []}

    _job('running', stages=[stage] if stage in STAGES else [])
    if not source or stage not in STAGES:
        return _early_fail("缺当前草稿源或段名无效：%s" % (stage or "（空）"))

    debug_job_id = str(payload.get("debug_job_id") or "")
    debug_result: Dict[str, Any] = {}
    debug_payload: Dict[str, Any] = {}
    if debug_job_id:
        job = st.get_job(debug_job_id) if hasattr(st, "get_job") else None
        if not isinstance(job, dict):
            return _early_fail("没有这个调试任务：%s" % debug_job_id)
        debug_result = _json_obj(job.get("result_json"))
        debug_payload = _json_obj(job.get("payload"))

    try:
        start, kw, toc_ctx, explore_ctx = _resolve_start(
            stage, source, url, keyword, debug_result, debug_payload)
    except ValueError as exc:
        return _early_fail(str(exc))

    runner.update_stage(job_id, 0, 1, stage)
    prep = await prepare_engine(job_id, run_dir)
    if prep.get("outcome") == "failed":
        return _early_fail("引擎准备失败：%s" % (prep.get("reason") or "未知原因"))

    run_events.append_state(run_dir, 'stage', 'running', stage=stage,
                            action='started', start=start)
    run = await run_stage(
        source, stage, start, timeout=timeout, job_id=job_id, run_dir=run_dir,
        keyword=kw, replace_existing=replace_existing,
        toc_url=toc_ctx, explore_url=explore_ctx,
        cookie=str(debug_payload.get("cookie") or ""),
        proxy=str(debug_payload.get("proxy") or ""))
    if not run.ok:
        _job('failed', passed=False, stop=run.reason[:200])
        return {"ok": False, "stage": stage, "reason": run.reason,
                "fields": run.fields}
    _job('done', passed=True)
    out: Dict[str, Any] = {
        "ok": True, "stage": stage, "reason": run.reason,
        "source": run.source, "fields": run.fields,
        "provisional": run.provisional,
    }
    if run.content_outcome is not None:
        out["content_outcome"] = run.content_outcome
    if run.header_apply is not None:
        out["header_apply"] = run.header_apply
    return out
