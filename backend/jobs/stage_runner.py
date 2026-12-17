# -*- coding: utf-8 -*-
"""单段执行（唯一一份）：材料读取 → 补全 → 落规则 → 引擎复跑验收 → 重试 → 落 webView/请求头。

生成链（空源四段顺序）与编辑页 AI 补全的整段模式（当前草稿种子）都调用 :func:`run_stage`；
差异只在入口地址与 ``replace_existing``——不另写一套提示词或验收。
所有段都以 ``_debug_once`` + ``segment_usable`` 的引擎复跑作为验收，不采信快验。
本模块不写数据库；返回通过验收后的工作源。
"""
from __future__ import annotations

import asyncio
import copy
import pathlib
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from backend.jobs import run_events, runner, stage_pipeline
from core.debug_result import page_of, step_of


#: 一段最多补几轮（含首轮之后的模型重试）。
STAGE_RETRIES = 2

#: 等待期间每多少秒写一条事件：用户要看得见「在等引擎」，而不是进度条不动
_BUSY_NOTICE_INTERVAL = 10.0


@dataclass
class StageRun:
    """一段执行的结果：只有 ``ok`` 为真时 ``source`` 才是通过引擎验收的工作源。"""

    stage: str = ""
    ok: bool = False
    reason: str = ""
    source: Dict[str, Any] = field(default_factory=dict)
    result: Dict[str, Any] = field(default_factory=dict)
    rows: List[Dict[str, Any]] = field(default_factory=list)
    fields: List[Dict[str, Any]] = field(default_factory=list)
    provisional: bool = False
    alternatives: Tuple[List[Dict[str, Any]], ...] = ()
    content_outcome: Optional[Dict[str, Any]] = None
    header_apply: Optional[Dict[str, Any]] = None
    step_url: str = ""
    needs_webview: bool = False
    start: str = ""
    unverified: bool = False
    fail_codes: List[str] = field(default_factory=list)
    budget: Dict[str, Any] = field(default_factory=dict)


async def prepare_engine(job_id: str, run_dir: pathlib.Path) -> Dict[str, Any]:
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
    run_events.append_state(run_dir, 'engine', 'prepared',
                            outcome=str(prep.get("outcome") or ""),
                            cost_sec=cost,
                            reason=str(prep.get("reason") or "")[:200])
    return prep


def _entry_url(structured: Dict[str, Any], group: str, key: str) -> str:
    """从上一段的 `structured` 里取下一步的入口地址（第一条非空）。"""
    rows = structured.get(group)
    if not isinstance(rows, list):
        return ""
    for row in rows:
        if isinstance(row, dict):
            got = str(row.get(key) or "").strip()
            if got:
                return got
    return ""


def _abs_url(url: str, base: str) -> str:
    """相对地址补绝对，**保留**规则产出的 `,{json}` 选项尾巴。

    **不能复用 `core.urls.rule_url`**：那个函数是「我们自己发请求前」用的，会剥选项
    （AGENTS #20）。这里的产物是交给 App 的调试 key——选项（如 `webView`）正是 App
    要读的，剥掉就变成「没渲染就起跑」。方向相反，理由必须留在注释里，否则下一个人
    会照 #20 把它改回收割版。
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
    return material_verdict(page.get("page_layer"), material_kind(page)) == VERDICT_NEEDS_RENDER


def clear_stage_rules(source: Dict[str, Any], stage: str) -> Dict[str, Any]:
    """清掉这一段在 ``FIELD_RULE_PATH`` 里的旧规则字段（返回新副本，不动入参）。

    只清本段字段：URL 模板（如 ``searchUrl``）与别段的规则不动；旧字段值由调用方
    另存用于继承 URL 选项。
    """
    from core.autofill import FIELD_RULE_PATH

    out = copy.deepcopy(source or {})
    for (stg, _field), path in FIELD_RULE_PATH.items():
        if stg != str(stage):
            continue
        group, _, key = path.partition(".")
        holder = out.get(group)
        if isinstance(holder, dict):
            holder.pop(key, None)
    return out


def inherit_stage_options(rows: List[Dict[str, Any]], stage: str,
                          old_source: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把旧源同字段规则上的 URL 选项继承到新规则（返回新列表）。"""
    from core.autofill import rule_path

    out: List[Dict[str, Any]] = []
    for row in rows or []:
        path = rule_path(stage, str(row.get("field") or ""))
        rule = row.get("rule")
        if path and rule:
            group, _, key = path.partition(".")
            holder = (old_source or {}).get(group)
            old = holder.get(key) if isinstance(holder, dict) else ""
            if old:
                from core.urls import inherit_rule_options

                merged = inherit_rule_options(rule, str(old))
                if merged and merged != rule:
                    row = {**row, "rule": merged}
        out.append(row)
    return out


def _inherit_fill_options(fill: stage_pipeline.StageFill, stage: str,
                          old_source: Dict[str, Any]) -> stage_pipeline.StageFill:
    rows = inherit_stage_options(list(fill.rows or []), stage, old_source)
    alternatives = tuple(inherit_stage_options(list(alt or []), stage, old_source)
                         for alt in (fill.alternatives or ()))
    return fill._replace(rows=rows, alternatives=alternatives)


async def _add_login_check(source: Dict[str, Any], url: str, stage: str, timeout: int,
                           job_id: str, run_dir: pathlib.Path,
                           cookie: str = "", proxy: str = "") -> str:
    """这一步被验证页拦住时，让模型写一条**源级**过验证规则（`loginCheckJs`）。

    返回值是 JS 正文（空串 = 没写出来）。**不在这里验收**：源级字段对不对只能靠
    「落进去再跑一次这段」看出来。
    """
    from core.repair.llm import LLMClient

    result = await stage_pipeline._debug_once(
        source, url, stage, timeout, job_id, run_dir, cookie=cookie, proxy=proxy)
    step = step_of(result, stage, {})
    page = page_of(result, step, {})
    material = str(page.get("html") or "")[:2000]
    if not material.strip():
        return ""
    prompt = ("站点返回了下面这份材料，而不是正常的站点数据：\n\n%s\n\n"
              "这是站点的浏览器验证（反爬挑战）。请为这个源写 `loginCheckJs`：\n"
              "它在每段拿到响应后、解析前执行，**返回值必须是一个响应对象**（不是字符串）。\n\n%s\n\n"
              "只输出 JS 本身，不要解释，不要包 <js> 标签。" % (material, stage_pipeline._LOGIN_CHECK_RULES))
    run_events.append_state(run_dir, 'login_check', 'running', stage=stage)
    try:
        text = await LLMClient().chat("你是书源规则助手，熟悉 Legado 的源级字段与 JS 扩展。",
                                      prompt)
    except Exception as exc:      # 模型不可用不是「源不行」，如实记下来
        run_events.append_state(run_dir, 'login_check', 'failed', stage=stage,
                                reason="%s: %s" % (type(exc).__name__, str(exc)[:120]))
        return ""
    from core.autofill import normalize_field_rule

    rule = normalize_field_rule("loginCheckJs", text)
    if not rule:
        run_events.append_state(run_dir, 'login_check', 'failed', stage=stage,
                                reason="模型没有给出规则")
    return rule


async def _apply_required_header(source: Dict[str, Any], outcome: Dict[str, Any],
                                 start: str, stage: str, timeout: int,
                                 job_id: str, run_dir: pathlib.Path,
                                 cookie: str = "", proxy: str = "") -> Dict[str, Any]:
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
            checked = await stage_pipeline._debug_once(
                patched, start, stage, timeout, job_id, run_dir,
                cookie=cookie, proxy=proxy)
            reprobe = await asyncio.to_thread(
                stage_pipeline.content_outcome_for, patched, start, stage, checked,
                shape_verified=True)
            ok = str(reprobe.get("status") or "") == "usable"
            return ok, "" if ok else "图片地址仍未通过复核"
        after = await stage_pipeline._debug_once(
            patched, start, "search", timeout, job_id, run_dir,
            cookie=cookie, proxy=proxy)
        ok, why = stage_pipeline.segment_usable(
            "search", after, str(patched.get("bookSourceUrl") or ""),
            source_type=int(patched.get("bookSourceType") or 0))
        return ok, why

    applied = apply_required_header(source, required, scope=scope, verify=verify)
    run_events.append_state(run_dir, 'material', 'header_applied', stage=stage,
                            status=applied.status, scope=applied.scope,
                            written=applied.written, reason=applied.reason[:160])
    return {"status": applied.status, "source": applied.source or source,
            "scope": applied.scope, "reason": applied.reason}


def _ensure_webview_start(start: str, stage: str, rows: List[Dict[str, Any]],
                          needs_webview: bool) -> Tuple[str, str]:
    """正文用 `webJs` 或规则写自渲染材料时，起跑 key 必须挂 ``{"webView":true}``。"""
    if not (needs_webview or (stage == "content" and any(
            str(r.get("field")) == "webJs" and str(r.get("rule") or "").strip()
            for r in rows))):
        return start, ""
    from core.urls import ensure_option

    after, state, why = ensure_option(start, "webView", True)
    if why:
        return start, "这一页的地址选项解析不了，没法挂 webView：%s" % why
    return (after if state != "already" else start), ""


async def run_stage(
    source: Dict[str, Any],
    stage: str,
    start: str,
    *,
    timeout: int,
    job_id: str,
    run_dir: pathlib.Path,
    keyword: str = "",
    guard_html: str = "",
    guard_book_url: str = "",
    replace_existing: bool = False,
    toc_url: str = "",
    explore_url: str = "",
    cookie: str = "",
    proxy: str = "",
    retries: int = STAGE_RETRIES,
    initial_result: Optional[Dict[str, Any]] = None,
    rejected: Optional[List[Dict[str, Any]]] = None,
    wants: Optional[List[str]] = None,
    on_phase: Optional[Any] = None,
    on_llm: Optional[Any] = None,
) -> StageRun:
    """执行一段：材料 → 补全 → 落规则 → 引擎复跑验收（失败带负样本重试）→ 落 webView/头。

    ``replace_existing=True``：先清掉该段旧规则字段再补全，所有必需字段重新提议；
    旧规则上的 URL 选项继承到新规则。返回不改数据库。
    ``initial_result`` 给定时第一次材料从该调试结果取（不再重跑一次引擎取材料）；
    ``on_phase(code, **data)`` 收统一进度阶段码（文案在消费侧）。
    """
    original_source = copy.deepcopy(source or {})
    working = (clear_stage_rules(original_source, stage)
               if replace_existing else copy.deepcopy(original_source))
    site_url = str(working.get("bookSourceUrl") or "")

    def _rule_text() -> str:
        return str((working.get("ruleContent") or {}).get("content") or "")

    phase_state = {"round": 1}
    budget: Dict[str, Any] = {}

    def _emit_phase(code: str, **data: Any) -> None:
        if on_phase is not None:
            try:
                on_phase(code, attempt=phase_state["round"], **data)
            except Exception:
                pass

    def _fail(reason: str, rows: Optional[List[Dict[str, Any]]] = None,
              result: Optional[Dict[str, Any]] = None, *,
              format_failure: bool = False) -> StageRun:
        rows_list = list(rows or [])
        if format_failure:
            final, unverified, fail_codes = stage_pipeline._stage_failure(rows_list, reason)
        else:
            final, unverified, fail_codes = str(reason or ""), False, []
        run_events.append_state(run_dir, 'stage', 'failed', stage=stage,
                                reason=final, fields=len(rows_list),
                                unverified=unverified, fail_codes=fail_codes)
        return StageRun(stage=stage, ok=False, reason=final, source=working,
                        result=dict(result or {}), rows=rows_list,
                        fields=stage_pipeline.field_states(rows_list),
                        unverified=unverified, fail_codes=fail_codes,
                        budget=dict(budget))

    material: Optional[stage_pipeline.StageMaterial] = None

    async def _plan(evidence: Optional[List[Dict[str, Any]]] = None,
                    result: Optional[Dict[str, Any]] = None,
                    material: Optional[stage_pipeline.StageMaterial] = None
                    ) -> Tuple[stage_pipeline.StageFill,
                               stage_pipeline.StageMaterial]:
        mat = material
        if mat is None:
            _emit_phase("reading_material")
            mat = await stage_pipeline.read_material(
                working, start, stage, timeout, job_id, run_dir,
                evidence if evidence is not None else rejected,
                result=result,
                guard_html=guard_html if stage == "toc" else "",
                cookie=cookie, proxy=proxy)
        else:
            mat = mat._replace(
                source=working,
                rejected=(evidence if evidence is not None else mat.rejected))
        _emit_phase("proposing_rules")
        fill = await stage_pipeline.plan_stage(mat, wants=wants, on_llm=on_llm)
        if replace_existing:
            fill = _inherit_fill_options(fill, stage, original_source)
        return fill, mat

    try:
        fill, material = await _plan(result=initial_result)
    except Exception as exc:  # 原因要走到界面（AGENTS #4）
        return _fail("%s 段补全没跑成：%s: %s"
                     % (stage, type(exc).__name__, str(exc)[:160]))

    if fill.blocked and not str(working.get("loginCheckJs") or "").strip():
        written = await _add_login_check(working, start, stage, timeout, job_id, run_dir,
                                         cookie=cookie, proxy=proxy)
        if written:
            working = {**working, "loginCheckJs": written}
            run_events.append_state(run_dir, 'login_check', 'done', stage=stage,
                                    rule=written)
            try:
                fill, material = await _plan()
            except Exception as exc:
                return _fail("%s 段补全没跑成：%s: %s"
                             % (stage, type(exc).__name__, str(exc)[:160]))
    if fill.blocked:
        return _fail("%s 段被站点的验证页拦住（%s）——这一段需要人工过验证后再生成"
                     % (stage, fill.blocked))

    if stage == "search" and not fill.rows:
        from backend.jobs.engine_verify import repair_search_encoding

        repaired = repair_search_encoding(
            working, fill.result, keyword=keyword, timeout=timeout,
            cookie=cookie, proxy=proxy)
        if repaired is not None:
            if repaired.status == "applied":
                working = repaired.source or working
                run_events.append_state(run_dir, 'stage', 'running', stage=stage,
                                        action='charset_applied')
                try:
                    fill, material = await _plan(result=repaired.result)
                except Exception as exc:
                    return _fail("%s 段补全没跑成：%s: %s"
                                 % (stage, type(exc).__name__, str(exc)[:160]))
            else:
                return _fail("搜索页是编码跳转壳，但 charset 落源未通过：%s"
                             % repaired.reason)

    result = dict(fill.result or {})
    rows = list(fill.rows or [])
    fill_reason = str(fill.reason or "")
    provisional = bool(fill.provisional)
    alternatives = tuple(fill.alternatives or ())
    needs_webview = False
    render_probed = False

    def _take(fill_now: stage_pipeline.StageFill) -> None:
        nonlocal result, rows, fill_reason, provisional, alternatives, needs_webview, budget
        result = dict(fill_now.result or {})
        rows = list(fill_now.rows or [])
        fill_reason = str(fill_now.reason or "")
        provisional = bool(fill_now.provisional)
        alternatives = tuple(fill_now.alternatives or ())
        needs_webview = bool(needs_webview or fill_now.needs_webview)
        budget = dict(fill_now.budget or {})

    _take(fill)

    def _apply_rows() -> str:
        nonlocal working, start
        _emit_phase("applying_rules")
        working = stage_pipeline._apply_rules(working, stage, rows)
        run_events.append_state(run_dir, 'stage', 'running', stage=stage,
                                action='rules_applied',
                                fields=[r.get("field") for r in rows])
        new_start, opt_why = _ensure_webview_start(start, stage, rows, needs_webview)
        if opt_why:
            return opt_why
        start = new_start
        return ""

    async def _probe_and_replan() -> bool:
        """失败驱动的一次渲染探测；成功则用渲染材料重排本段（就地更新值）。"""
        nonlocal fill, material, render_probed
        if render_probed:
            return False
        render_probed = True
        rendered = await stage_pipeline.probe_render(
            material, result=result, source=working,
            cookie=cookie, proxy=proxy)
        if rendered is None:
            return False
        material = rendered
        try:
            fill, material = await _plan(material=material)
        except Exception as exc:
            fill = stage_pipeline.StageFill(
                {}, [], "%s 段补全没跑成：%s: %s"
                % (stage, type(exc).__name__, str(exc)[:160]))
        _take(fill)
        return True

    if not rows:
        if await _probe_and_replan() and fill.blocked:
            return _fail("%s 段被站点的验证页拦住（%s）——这一段需要人工过验证后再生成"
                         % (stage, fill.blocked))
        if not rows:
            return _fail(fill_reason or "没有可用的规则", rows, result)

    opt_why = _apply_rows()
    if opt_why:
        return _fail(opt_why, rows, result)

    async def _check(rows_now: List[Dict[str, Any]]
                     ) -> Tuple[Dict[str, Any], bool, str, bool]:
        _emit_phase("verifying")
        checked = await stage_pipeline._debug_once(
            working, start, stage, timeout, job_id, run_dir,
            cookie=cookie, proxy=proxy)
        ok, why = stage_pipeline.segment_usable(
            stage, checked, site_url,
            source_type=int(working.get("bookSourceType") or 0),
            rule=_rule_text())
        guard_failed = False
        if ok and stage == "toc" and guard_book_url:
            guard = await stage_pipeline._debug_once(
                working, "++" + guard_book_url, "toc", timeout, job_id, run_dir,
                cookie=cookie, proxy=proxy)
            g_ok, g_why = stage_pipeline.segment_usable(
                "toc", guard, site_url,
                source_type=int(working.get("bookSourceType") or 0),
                rule=_rule_text())
            if not g_ok:
                ok = False
                guard_failed = True
                why = ("目录规则只在「章节最全」的书上成立（另一本取到 0 条）：%s"
                       % str(g_why or "")[:120])
                run_events.append_state(run_dir, 'candidate', 'weak', stage="toc",
                                        reason=why[:160])
        if not ok and material is not None and material.render_unsettled:
            from backend.jobs.debug_materials import unsettled_note

            why = "%s；%s" % (why, unsettled_note(
                material.render_settle_reason, material.render_settle_idle_ms))
        return checked, bool(ok), str(why or ""), guard_failed

    result, ok, why, guard_failed = await _check(rows)

    if not ok and not guard_failed and await _probe_and_replan():
        if fill.blocked:
            return _fail("%s 段被站点的验证页拦住（%s）——这一段需要人工过验证后再生成"
                         % (stage, fill.blocked))
        if not rows:
            return _fail(fill_reason or ("%s；渲染后仍没有可用的规则" % why),
                         rows, result)
        opt_why = _apply_rows()
        if opt_why:
            return _fail(opt_why, rows, result)
        result, ok, why, guard_failed = await _check(rows)

    # 模型有随机性：不通过就带负样本再补一轮（上限由 `retries` 定）。
    for retry_round in range(1, int(retries)):
        if ok:
            break
        phase_state["round"] = retry_round + 1
        _emit_phase("retrying", detail_code="engine_failed")
        evidence = stage_pipeline._rejected_evidence(stage, rows, result)
        run_events.append_state(
            run_dir, 'stage', 'running', stage=stage, action='retry',
            round=retry_round, reason=why[:120],
            rejected=[e["rule"] for e in evidence])
        try:
            retry, material = await _plan(evidence=evidence, material=material)
        except Exception as exc:
            why = "重试没跑成：%s" % str(exc)[:120]
            break
        if not retry.rows:
            if retry.reason:
                why = "%s；重试未生成规则：%s" % (why, retry.reason)
            break
        _take(retry)
        opt_why = _apply_rows()
        if opt_why:
            return _fail(opt_why, rows, result)
        result, ok, why, guard_failed = await _check(rows)
        if not ok and not guard_failed and await _probe_and_replan():
            if fill.blocked:
                return _fail("%s 段被站点的验证页拦住（%s）——这一段需要人工过验证后再生成"
                             % (stage, fill.blocked))
            if not rows:
                return _fail(fill_reason or ("%s；渲染后仍没有可用的规则" % why),
                             rows, result)
            opt_why = _apply_rows()
            if opt_why:
                return _fail(opt_why, rows, result)
            result, ok, why, guard_failed = await _check(rows)

    content_outcome: Optional[Dict[str, Any]] = None
    header_apply: Optional[Dict[str, Any]] = None
    if ok:
        stage_pipeline.mark_engine(rows)
        if stage == "content":
            content_outcome = stage_pipeline.content_outcome_for(
                working, start, stage, result, facts={}, shape_verified=True)
            if content_outcome.get("status") == "unverifiable":
                run_events.append_state(
                    run_dir, 'candidate', 'skipped', stage=stage,
                    reason="图片地址本机无法判定：%s"
                           % str(content_outcome.get("why") or "")[:120])
            header_apply = await _apply_required_header(
                working, content_outcome, start, stage, timeout, job_id, run_dir,
                cookie=cookie, proxy=proxy)
            working = header_apply.get("source") or working
        if stage == "search":
            facts = stage_pipeline._entry_facts(stage, result, {}, keyword=keyword)
            if stage_pipeline._weak_search_evidence(facts):
                ok = False
                why = "证据不足：书名与搜索词的相关性过低（可能选中导航/页脚）"
                run_events.append_state(run_dir, 'candidate', 'weak', stage=stage,
                                        items=facts["items"],
                                        keyword_hits=facts["keyword_hits"])
    if not ok:
        return _fail(why, rows, result, format_failure=True)

    if stage_needs_render(result, stage) or needs_webview:
        from backend.jobs.engine_verify import verify_inputs, verify_webview

        v_toc = str(toc_url or "")
        if stage == "toc":
            # 目录段复核的是「产出目录页地址的那条规则」：用本次 toc 结果的实际地址，
            # 不能用生成链上一段的详情页地址顶替。
            v_toc = str(step_of(result, stage, {}).get("url") or "") or v_toc
        v_explore = str(explore_url or working.get("exploreUrl") or "")
        if not v_toc:
            try:
                vin = verify_inputs(working, result, {"key": start},
                                    fallback_keyword=keyword)
                v_toc = str(vin.get("toc_url") or "")
                if not v_explore:
                    v_explore = str(vin.get("explore_url") or "")
            except Exception:
                pass
        try:
            landed = await asyncio.to_thread(
                verify_webview, working, stage, keyword=keyword, toc_url=v_toc,
                explore_url=v_explore, timeout=timeout, cookie=cookie, proxy=proxy)
        except Exception as exc:
            reason = "webView 复核失败：%s: %s" % (type(exc).__name__, str(exc)[:160])
            run_events.append_state(run_dir, 'material', 'webview_rejected',
                                    stage=stage, path="", reason=reason[:200])
            return _fail(reason, rows, result)
        if landed.status in ("applied", "already"):
            working = landed.source or working
            if landed.status == "already":
                run_events.append_state(run_dir, 'material', 'webview_skipped',
                                        stage=stage, reason="已经配置 webView")
            else:
                run_events.append_state(
                    run_dir, 'material', 'webview_applied', stage=stage,
                    path=landed.path, shape=landed.shape,
                    before=landed.before[:200], after=landed.after[:200])
        else:
            reason = "webView 复核失败：%s" % (landed.reason or "未知原因")
            run_events.append_state(run_dir, 'material', 'webview_rejected',
                                    stage=stage, path=str(landed.path or ""),
                                    reason=reason[:200])
            return _fail(reason, rows, result)

    step_url = str(step_of(result, stage, {}).get("url") or "")
    run_events.append_state(run_dir, 'stage', 'done', stage=stage,
                            reason=why, fields=len(rows))
    return StageRun(stage=stage, ok=True, reason=why, source=working,
                    result=result, rows=rows,
                    fields=stage_pipeline.field_states(rows),
                    provisional=provisional, alternatives=alternatives,
                    content_outcome=content_outcome, header_apply=header_apply,
                    step_url=step_url, needs_webview=needs_webview,
                    start=start, budget=dict(budget))
