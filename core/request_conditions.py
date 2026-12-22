# -*- coding: utf-8 -*-
"""请求条件：失败分类、候选（charset / webView / 请求头）、唯一写入口与补丁契约。

落地/复核在 backend.jobs.engine_verify.verify_option（唯一引擎执行）。
本模块不跑引擎、不做"看起来可以"的判断：缺口码与失败种类只由这里判一次。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, NamedTuple, Optional, Tuple


@dataclass(frozen=True)
class SourcePatch:
    """一处源改动：点分路径 + 改前/改后文本。前端按 path 通用落草稿。"""

    path: str
    before: str
    after: str


#: 与防盗链/接口门禁相关、且能离线复现的头（大小写不敏感）
INTERESTING_HEADERS = ("referer", "origin", "x-requested-with", "accept-language")


def network_header_candidates(entries: Any) -> List[Dict[str, str]]:
    """抓包 entries → 去重后的候选头集合列表（每项是一组要一起带的头）。"""
    out: List[Dict[str, str]] = []
    seen = set()
    for entry in (entries or []):
        if not isinstance(entry, dict):
            continue
        raw = entry.get("headers")
        if not isinstance(raw, dict):
            continue
        cand = {str(k): str(v) for k, v in raw.items()
                if str(k).lower() in INTERESTING_HEADERS and str(v).strip()}
        if not cand:
            continue
        key = tuple(sorted(cand.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append(cand)
    return out


@dataclass(frozen=True)
class OptionCandidate:
    """一个请求条件候选：options 落到 source 还是 url 选项，附证据与代价（越小越先试）。"""

    options: Dict[str, Any]
    scope: str                    # "source" | "url"
    evidence: str = ""
    cost: int = 0


class AutofixOutcome(NamedTuple):
    status: str                   # applied | already | none | needs_evidence
    source: Dict[str, Any]
    candidate: Optional[OptionCandidate]
    attempts: List[Dict[str, Any]]
    path: str = ""
    before: str = ""
    after: str = ""
    reason: str = ""
    patches: List[SourcePatch] = ()


def header_option_candidates(entries: Any) -> List[OptionCandidate]:
    """抓包证据 → 源级请求头候选（去重、按出现序；只有抓包确实带过的头）。"""
    return [OptionCandidate(options=h, scope="source", evidence="抓包请求头", cost=10 + i)
            for i, h in enumerate(network_header_candidates(entries))]


def webview_candidate(evidence: str = "需渲染", cost: int = 20) -> OptionCandidate:
    """渲染候选：apply_request_options(scope="url") 会复用 core.url_rules 的 webView 改写。"""
    return OptionCandidate(options={"webView": True}, scope="url", evidence=evidence, cost=cost)


def charset_candidates(values, evidence: str = "响应编码", cost: int = 5) -> List[OptionCandidate]:
    out: List[OptionCandidate] = []
    seen = set()
    for i, value in enumerate(values or []):
        text = str(value or "").strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(OptionCandidate(options={"charset": text}, scope="url",
                                       evidence=evidence, cost=cost + i))
    return out


def decode_candidates(charsets=None) -> List[OptionCandidate]:
    """脚本解码失败类：先试 charset（更轻），再试 webView。"""
    return charset_candidates(charsets) + [webview_candidate("脚本解码失败/需渲染", 20)]


def candidates_for_gap(kind: str, *, charsets=None, network=None) -> List[OptionCandidate]:
    """失败码 -> 有序候选。证据不足的类别返回空，交给 agent_plan 缺口（不猜）。"""
    if kind == "decode_failed":
        return decode_candidates(charsets or ["GB18030", "UTF-8"])
    if kind == "needs_render":
        return [webview_candidate()]
    if kind == "blocked":
        return header_option_candidates(network or [])
    return []


def _rejected(path: str = "", before: str = "", reason: str = "") -> Dict[str, Any]:
    return {"path": path, "source": None, "before": before, "after": "",
            "shape": "", "reason": reason}


def apply_request_options(source: Dict[str, Any], stage: str, options: Dict[str, Any],
                          *, scope: str = "url") -> Dict[str, Any]:
    """把一组请求选项落到源上（唯一写入口，不含复核）。

    scope=url：落到「这一步的 URL 规则」的选项里（落点由 core.url_rules.resolve_url_rule 定）。webView 复用 core.url_rules.patch_url_rule；
      其它键（charset/method/body…）用 core.urls.ensure_option，仅支持字面量 URL 模板
      （取值规则形态的通用选项暂不支持，返回原因，不瞎改）。
    scope=source：选项即请求头字典，并进源级 header（复用 core.fetch.merge_header_text）。
    """
    opts = {str(k): v for k, v in (options or {}).items()}
    if not opts:
        return {"path": "", "source": None, "before": "", "after": "",
                "shape": "already", "reason": "没有要写的选项"}

    if scope == "source":
        from core.fetch import merge_header_text, parse_source_header

        wanted = {k: str(v) for k, v in opts.items() if str(v).strip()}
        before = str((source or {}).get("header") or "")
        existing, _why = parse_source_header(before)
        if all(str(existing.get(k, "")) == v for k, v in wanted.items()):
            return {"path": "header", "source": None, "before": before, "after": before,
                    "shape": "already", "reason": "源 header 已包含这些值"}
        merged, why = merge_header_text(before, wanted)
        if why:
            return _rejected("header", before, why)
        patched = copy.deepcopy(source)
        patched["header"] = merged
        return {"path": "header", "source": patched, "before": before, "after": merged,
                "shape": "source", "reason": ""}

    if scope != "url":
        return _rejected("", "", "未知作用域：%s" % scope)

    from core.url_rules import (patch_url_rule, resolve_url_rule,
                               set_rule_path_value)
    from core.urls import ensure_option

    resolved = resolve_url_rule(source, stage)
    if not resolved.path:
        return _rejected("", "", resolved.reason)
    path = resolved.path
    before = resolved.value
    literal = resolved.literal

    if set(opts) == {"webView"}:
        after, shape, why = patch_url_rule(before, literal=literal)
        if why:
            return _rejected(path, before, why)
        if shape == "already":
            return {"path": path, "source": None, "before": before, "after": after,
                    "shape": "already", "reason": "这条规则已经带 webView 选项"}
        patched = copy.deepcopy(source)
        set_rule_path_value(patched, path, after)
        return {"path": path, "source": patched, "before": before, "after": after,
                "shape": shape, "reason": ""}

    if not literal:
        return _rejected(path, before, "该规则不是字面量 URL，通用选项暂不支持（需扩展 patch_url_rule）")
    after, shape = before, ""
    for name, value in opts.items():
        after, shape, why = ensure_option(after, name, value)
        if why:
            return _rejected(path, before, why)
    if after == before:
        return {"path": path, "source": None, "before": before, "after": after,
                "shape": "already", "reason": "选项已存在"}
    patched = copy.deepcopy(source)
    set_rule_path_value(patched, path, after)
    return {"path": path, "source": patched, "before": before, "after": after,
            "shape": shape or "merged", "reason": ""}


#: 失败种类：只在候选层内部使用，不对外当第二套缺口词表。
KIND_OK = "ok"
KIND_BLOCKED = "blocked"
KIND_DECODE_FAILED = "decode_failed"
KIND_NEEDS_RENDER = "needs_render"
KIND_SCRIPT_ERROR = "script_error"
KIND_ENGINE_ERROR = "engine_error"
KIND_UNKNOWN = "unknown"

#: 缺口码：与 `core.agent_plan.GAP_CODES` 同一套词。请求条件类失败统一成一档——
#: 编码、渲染、拦截页的下一步动作相同（换请求条件再复核），不该拆成三个码。
GAP_REQUEST_CONDITION = "request_condition"
GAP_SCRIPT_ERROR = "script_error"
GAP_ENGINE_ERROR = "engine_error"
GAP_OK = "ok"
GAP_UNKNOWN = "unknown"

DECODE_MARKERS = ("Malformed UTF-8", "Malformed input")


@dataclass(frozen=True)
class FailureEvidence:
    """一次失败判定的输入：调用方只填自己真拿到的事实，读不到的留空。

    ``page_layer`` 来自调试结果（repair 任务）；``rendered`` / ``render_reason`` /
    ``step_name`` / ``layer`` 来自 agent_plan 的上下文摘要。两条入口交同一份判据，
    不再各写一套「要不要渲染」的条件。
    """

    step: Dict[str, Any] = field(default_factory=dict)
    page_layer: Optional[Dict[str, Any]] = None
    material_kind: str = ""
    material_verdict: str = ""
    page_error: str = ""
    rendered: Optional[bool] = None
    render_reason: str = ""
    step_name: str = ""
    layer: str = ""


def classify_failure(ev: FailureEvidence) -> Tuple[str, str, Dict[str, Any]]:
    """一步没通过时返回 ``(缺口码, 失败种类, evidence)``。

    缺口码属于 agent_plan 的 GAP_CODES；失败种类决定候选（charset/webView/header）。
    结构证据优先（page_layer/material），错误归因复用 `core.jvm_health.classify_cause`；
    判不准给 unknown，不猜。
    Malformed UTF-8 -> decode_failed；规则脚本执行异常 -> script_error；
    引擎自身异常 -> engine_error。
    """
    from core.page_layer import (VERDICT_BLOCKED, VERDICT_NEEDS_RENDER,
                                 material_verdict)

    step = ev.step if isinstance(ev.step, dict) else {}
    page_layer = ev.page_layer if isinstance(ev.page_layer, dict) else {}
    detail = str(step.get("detail") or step.get("reason")
                 or step.get("error") or step.get("rule_error") or "")
    verdict = str(step.get("verdict") or "")
    pv = str(ev.material_verdict or "") or material_verdict(page_layer, ev.material_kind)
    evidence: Dict[str, Any] = {"verdict": verdict, "material": pv}

    if pv == VERDICT_BLOCKED:
        evidence["fact"] = "材料不是站点本身"
        return GAP_REQUEST_CONDITION, KIND_BLOCKED, evidence
    nav = page_layer.get("navigation")
    if isinstance(nav, dict) and nav.get("needs_url_encoding"):
        evidence["fact"] = "navigation.needs_url_encoding"
        return GAP_REQUEST_CONDITION, KIND_DECODE_FAILED, evidence
    # 引擎的脚本异常常落在这一步的 values（事件行）里，不在 detail：一起扫，
    # 否则 Malformed UTF-8 会被判成 unknown（就是当前这条的根因）。
    probe_text = detail
    values = step.get("values")
    if isinstance(values, list):
        probe_text += " " + " ".join(str(v) for v in values[:80])
    # agent_plan 的上下文只有摘要：`values` 由 `core.agent_context` 拼成有界文本
    probe_text += " " + str(step.get("values_text") or "")
    probe_text += " " + str(ev.page_error or "")
    low = probe_text.lower()
    for marker in DECODE_MARKERS:
        if marker.lower() in low:
            evidence["marker"] = marker
            evidence["detail"] = detail[:160]
            return GAP_REQUEST_CONDITION, KIND_DECODE_FAILED, evidence
    from core.jvm_health import CAUSE_RULE, CAUSE_SELF, classify_cause

    cause = classify_cause({"reason": probe_text})
    if cause == CAUSE_SELF:
        evidence["detail"] = detail[:160] or probe_text[:160]
        return GAP_ENGINE_ERROR, KIND_ENGINE_ERROR, evidence
    if cause == CAUSE_RULE:
        evidence["detail"] = detail[:160] or probe_text[:160]
        return GAP_SCRIPT_ERROR, KIND_SCRIPT_ERROR, evidence
    if pv == VERDICT_NEEDS_RENDER:
        # 渲染试过但失败了（浏览器不可用等）：同一个修复再跑一遍只会得到同一条原因。
        # 原因是事实，原样交给上层，不冒充「还没走渲染」（AGENTS #4）。
        if ev.render_reason:
            evidence["fact"] = "渲染没成：%s" % ev.render_reason
            evidence["detail"] = ev.render_reason
            return GAP_UNKNOWN, KIND_UNKNOWN, evidence
        evidence["fact"] = "material.needs_render"
        return GAP_REQUEST_CONDITION, KIND_NEEDS_RENDER, evidence
    # 没有 page_layer 的入口（agent_plan 的上下文只有摘要）用显式渲染事实。
    # 只认 ``rendered is False``：读不到不是「没渲染」（AGENTS #12）。
    if (ev.rendered is False and not ev.render_reason
            and ev.step_name == "content" and ev.layer in ("L2", "L3")
            and verdict != "pass"):
        evidence["fact"] = "page_rendered is False"
        return GAP_REQUEST_CONDITION, KIND_NEEDS_RENDER, evidence
    if verdict == "pass":
        return GAP_OK, KIND_OK, evidence
    evidence["detail"] = detail[:160]
    return GAP_UNKNOWN, KIND_UNKNOWN, evidence
