# -*- coding: utf-8 -*-
"""调试任务行 + 当前草稿 → `/agent-plan` 的规范化事实快照。

判据都在 `core`：这里只读一次任务结果，把 `core.page_layer` / `core.quality` /
`core.url_rules` 已经定义好的事实交给 `core.agent_context` 的白名单。前端只报引用
（`debug_job_id + step + source`），不再拼 layer/page/step 事实。

读不到的事实不补默认值（AGENTS #12）：没有任务行时只给 `no_engine` 需要的输入，
不伪造 `page_id` / `verdict` / `values_count`。
"""
from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from backend.jobs import debug_materials
from core.autofill import FIELD_RULE_PATH, REQUIRED_FIELDS
from core.debug_result import page_of, step_of
from core.debug_steps import PAGE_IDS, want_of_page
from core.quality import safe_int
from core.url_rules import URL_RULES, resolve_url_rule, rule_path_value

#: 解析过的任务事实（result/payload/source）——同一份大 result_json 不要每次 plan 重解析。
#: LRU 有界；只按 (job_id, updated_at) 缓存，没有 updated_at 的测试行不缓存（避免脏读）。
_JOB_CACHE: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_JOB_CACHE_MAX = 16


def _job_facts(job: Any) -> Dict[str, Any]:
    if not isinstance(job, dict):
        return {"result": {}, "job_src": {}, "payload": {}}
    job_id = str(job.get("id") or "")
    updated = str(job.get("updated_at") or "")
    raw_result = str(job.get("result_json") or "")
    key = ((job_id, updated, str(job.get("status") or ""), len(raw_result))
           if (job_id and updated) else None)
    if key is not None and key in _JOB_CACHE:
        _JOB_CACHE.move_to_end(key)
        return _JOB_CACHE[key]
    try:
        result = json.loads(raw_result or "{}")
    except ValueError:
        result = {}
    if not isinstance(result, dict):
        result = {}
    facts = {
        "result": result,
        "job_src": _job_source(job),
        "payload": _payload(job),
    }
    if key is not None:
        _JOB_CACHE[key] = facts
        while len(_JOB_CACHE) > _JOB_CACHE_MAX:
            _JOB_CACHE.popitem(last=False)
    return facts

#: `segment_usable` 接受的分段（正文/列表/详情；explore 不在其判据表里）。
_SEGMENT_STAGES = ("search", "bookUrl", "toc", "content")


def model_available(override: Optional[bool] = None) -> bool:
    """模型是否可用：显式覆盖优先，否则读本机 LLM 配置。"""
    if isinstance(override, bool):
        return override
    from core.repair.llm import build_llm_config

    return bool(build_llm_config().enabled)


def _payload(job: Any) -> Dict[str, Any]:
    raw = (job or {}).get("payload")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _job_source(job: Any) -> Dict[str, Any]:
    try:
        return debug_materials.job_source(job)
    except Exception:
        return {}


def _values_count(step_name: str, structured: Any) -> Optional[int]:
    """这一步结构化结果里的取值条数；没有结构化结果 = 读不到（None，不当成 0）。"""
    if not isinstance(structured, dict):
        return None
    if step_name in ("search", "explore"):
        total = structured.get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            return max(0, int(total))
        items = structured.get("items")
        if isinstance(items, list):
            return len(items)
        return None
    if step_name == "toc":
        total = structured.get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            return max(0, int(total))
        for key in ("chapters", "chapter_list"):
            rows = structured.get(key)
            if isinstance(rows, list):
                return len(rows)
        return None
    if step_name == "bookUrl":
        keys = ("name", "author", "kind", "word_count", "last_chapter",
                "intro", "cover_url", "toc_url")
        return sum(1 for key in keys if str(structured.get(key) or "").strip())
    if step_name == "content":
        if "content" not in structured:
            return None
        return 1 if str(structured.get("content") or "").strip() else 0
    return None


def _stage_usable(step_name: str, result: Any, job_src: Dict[str, Any],
                  payload: Dict[str, Any]) -> Optional[tuple]:
    """这一段真的产出可用结果了吗 → ``(bool, reason)``；判不了返回 None。"""
    if step_name not in _SEGMENT_STAGES or not isinstance(result, dict) or not result:
        return None
    from core.quality import segment_usable

    source = job_src if isinstance(job_src, dict) else {}
    site_url = str(source.get("bookSourceUrl") or "")
    has_type = "bookSourceType" in source
    source_type = safe_int(source.get("bookSourceType", 0)) if has_type else None
    rule = ""
    if step_name == "content":
        content_rule = source.get("ruleContent") or {}
        if isinstance(content_rule, dict):
            rule = str(content_rule.get("content") or "")
    book_url = ""
    if step_name == "toc":
        from backend.jobs.engine_verify import verify_inputs

        try:
            book_url = str(verify_inputs(source, result, payload).get("book_url") or "")
        except Exception:
            book_url = ""
    ok, why = segment_usable(step_name, result, site_url, source_type=source_type,
                             rule=rule, book_url=book_url)
    return bool(ok), str(why or "")


def step_stage_usable(step_name: str, result: Any, source: Any,
                      payload: Any = None) -> Optional[tuple]:
    """公开的「这一段在给定结果里可用吗」判据（阶段助手/脚本修复共用）。

    与任务行快照走同一份 `_stage_usable`：调用方手里已有结果体与源时不再造一个
    假任务行，也不在其他模块重写一遍 `segment_usable` 的调用。
    """
    return _stage_usable(
        step_name, result,
        source if isinstance(source, dict) else {},
        payload if isinstance(payload, dict) else {})


def _rule_groups_for(step_name: str) -> List[str]:
    from core.verify import RULE_GROUP_TO_STEPS

    groups = [group for group, steps in RULE_GROUP_TO_STEPS.items()
              if step_name in steps]
    # 发现页与搜索页共用 ruleSearch 的解析器（DebugService.matchedRuleOf）
    if step_name == "explore" and "ruleSearch" not in groups:
        groups.append("ruleSearch")
    return groups


def _step_stale(step_name: str, job_src: Dict[str, Any],
                draft: Dict[str, Any]) -> Optional[bool]:
    """草稿这一步用到的规则和调试任务里的源不一致吗；比较不了返回 None。"""
    if not job_src or not draft:
        return None
    groups = _rule_groups_for(step_name)
    spec = URL_RULES.get(step_name)
    has_rules = bool(groups) or spec is not None
    if not has_rules:
        return None
    for group in groups:
        old = job_src.get(group) or {}
        new = draft.get(group) or {}
        if not isinstance(old, dict):
            old = {}
        if not isinstance(new, dict):
            new = {}
        if old != new:
            return True
    if spec is not None:
        old_rule = resolve_url_rule(job_src, step_name)
        new_rule = resolve_url_rule(draft, step_name)
        if old_rule.path != new_rule.path or old_rule.value != new_rule.value:
            return True
    return False


def _rule_empty(step_name: str, source: Dict[str, Any]) -> Optional[bool]:
    fields = REQUIRED_FIELDS.get(step_name)
    if not fields or not source:
        return None
    paths = [FIELD_RULE_PATH.get((step_name, field), "") for field in fields]
    paths = [path for path in paths if path]
    if not paths:
        return None
    return all(not rule_path_value(source, path).strip() for path in paths)


def _webview_unsupported(result: Any, step_row: Dict[str, Any]) -> Optional[bool]:
    if not isinstance(result, dict) or result.get("source") != "jvm":
        return None
    items = result.get("webview_unsupported")
    if not isinstance(items, list):
        return None
    url = str((step_row or {}).get("url") or "").strip()
    if not url:
        return None
    for item in items:
        if not isinstance(item, dict) or item.get("phase") != "debug":
            continue
        if str(item.get("url") or "").strip() == url:
            return True
    return None


def _page_facts(page: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"present": bool(page)}
    if not page:
        return out
    if isinstance(page.get("rendered"), bool):
        out["rendered"] = page["rendered"]
    reason = str(page.get("render_reason") or "")
    if reason:
        out["render_reason"] = reason
    if isinstance(page.get("render_settled"), bool):
        out["render_settled"] = page["render_settled"]
    settle_reason = str(page.get("settle_reason") or "")
    if settle_reason:
        out["settle_reason"] = settle_reason
    settle_idle = page.get("settle_idle_ms")
    if isinstance(settle_idle, int) and not isinstance(settle_idle, bool) and settle_idle >= 0:
        out["settle_idle_ms"] = settle_idle
    layer = page.get("page_layer")
    layer = layer if isinstance(layer, dict) else {}
    if layer.get("unsure"):
        out["unsure"] = str(layer.get("unsure"))
    if isinstance(layer.get("has_wanted"), bool):
        out["has_wanted"] = layer["has_wanted"]
    if isinstance(layer.get("stats"), dict):
        out["stats"] = layer["stats"]
    if isinstance(layer.get("evidence"), list):
        out["evidence"] = layer["evidence"]
    if layer.get("login_marker"):
        out["login_marker"] = str(layer.get("login_marker"))
    return out


def plan_snapshot(*, store: Any, debug_job_id: str = "", step: str = "",
                  source: Optional[Dict[str, Any]] = None, channel: str = "",
                  capabilities: Optional[Dict[str, bool]] = None,
                  llm_ready: bool = False) -> Dict[str, Any]:
    """组装 `build_agent_context` 的白名单快照（所有事实从任务行与草稿读）。"""
    draft = dict(source) if isinstance(source, dict) and source else {}
    job = None
    result: Any = {}
    result_all: Any = {}
    engine_error = ""
    step_row: Dict[str, Any] = {}
    page: Optional[Dict[str, Any]] = None
    job_src: Dict[str, Any] = {}
    payload: Dict[str, Any] = {}
    if str(debug_job_id or "").strip():
        job = store.get_job(debug_job_id)
        facts = _job_facts(job) if isinstance(job, dict) else {}
        result_all = facts.get("result") or {}
        step_row = step_of(result_all, step, {}) if result_all else {}
        if step_row:
            page = page_of(result_all, step_row)
            result = result_all
        else:
            step_row, page, result = {}, None, {}
            raw_error = (str(result_all.get("error") or "").strip()
                         if isinstance(result_all, dict) else "")
            if raw_error:
                engine_error = raw_error
        step_row = step_row if isinstance(step_row, dict) else {}
        page = page if isinstance(page, dict) else None
        job_src = facts.get("job_src") or {}
        payload = facts.get("payload") or {}
    current = draft or job_src

    source_type = safe_int((job_src or current).get("bookSourceType", 0))
    want = want_of_page(PAGE_IDS.get(step, ""), source_type)
    target: Dict[str, Any] = {"step": step, "want": want}
    rule_empty = _rule_empty(step, current)
    if isinstance(rule_empty, bool):
        target["rule_empty"] = rule_empty

    page_layer = page.get("page_layer") if isinstance(page, dict) else None
    page_layer = page_layer if isinstance(page_layer, dict) else {}
    material_kind = ""
    material_verdict = ""
    if page is not None:
        from core.jvm_debug import material_kind as kind_of
        from core.page_layer import material_verdict as verdict_of

        material_kind = kind_of(page)
        material_verdict = verdict_of(page_layer, material_kind)

    step_facts: Dict[str, Any] = {}
    if step_row:
        verdict = str(step_row.get("verdict") or "")
        values_count = _values_count(
            step, step_row.get("structured") if isinstance(step_row.get("structured"), dict) else None)
        stage = _stage_usable(step, result, job_src, payload)
        step_facts = {
            "verdict": verdict,
            "reason": str(step_row.get("reason") or ""),
            "detail": str(step_row.get("detail") or ""),
            "rule_error": str(step_row.get("rule_error") or ""),
            "page_id": str(step_row.get("page_id") or ""),
            "url": str(step_row.get("url") or ""),
        }
        raw_values = step_row.get("values")
        if isinstance(raw_values, list):
            step_facts["values"] = [str(item) for item in raw_values[:20]]
        if values_count is not None:
            step_facts["values_count"] = values_count
        stale = _step_stale(step, job_src, draft)
        if isinstance(stale, bool):
            step_facts["stale"] = stale
        if stage is not None:
            step_facts["stage_usable"] = stage[0]
            if stage[1]:
                step_facts["stage_reason"] = stage[1]

    html = str((page or {}).get("html") or "")
    login_wall = None
    if html.strip():
        from core.jvm_health import is_login_wall

        login_wall = is_login_wall(html, bool(current.get("enabledCookieJar")))
    signals: Dict[str, Any] = {
        "can_suggest": bool(html.strip()),
        "llm_ready": bool(llm_ready),
    }
    if login_wall is not None:
        signals["login_wall"] = login_wall

    effective_channel = str(channel or "")
    if not effective_channel and isinstance(result, dict):
        effective_channel = str(result.get("source") or "")
    caps = {str(k): bool(v) for k, v in (capabilities or {}).items()}
    if not caps and effective_channel == "jvm":
        caps = {"jvm_debug": True}

    snapshot: Dict[str, Any] = {
        "target": target,
        "step": step_facts,
        "page": _page_facts(page),
        "channel": effective_channel,
        "signals": signals,
        "capabilities": caps,
    }
    if page_layer:
        snapshot["page_layer"] = page_layer
    if material_kind:
        snapshot["material_kind"] = material_kind
    if material_verdict:
        snapshot["material_verdict"] = material_verdict
    unsupported = _webview_unsupported(result, step_row)
    if unsupported:
        snapshot["webview_unsupported"] = True
    runtime = step_row.get("runtime") if isinstance(step_row.get("runtime"), dict) else {}
    if runtime:
        snapshot["runtime"] = runtime
    network = result.get("network") if isinstance(result, dict) else None
    if isinstance(network, list):
        snapshot["network"] = network
    if engine_error:
        snapshot["engine_error"] = engine_error
    return snapshot
