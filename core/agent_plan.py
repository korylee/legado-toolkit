# -*- coding: utf-8 -*-
"""首屏五格决策的判据：缺口唯一、fix 与 probe 分栏、AI 只认合格材料（规矩见 AGENTS #24）。

判据只此一份：界面、受限 Agent（`core.agent_router`）与以后的批处理都要回答「这一步下一步
做什么」，别处只消费它的输出。

**中文句子不在这里**：这里只出**码**与**动作种类**，取词在消费侧；两侧逐项比对由
`tests/test_agent_plan.py` 钉住。

两条本地约定：`GAP_CODES` 的**元组顺序就是优先级**（只取第一个，其余进 `deferred_gaps`）；
**没给的事实不当成假**（读不到 ≠ 没有，AGENTS #12），每条判据都先确认那个事实真的在上下文里。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from core.agent_actions import fix_kinds, probe_kinds

#: 缺口码：**元组顺序就是优先级**。前端按这些码取中文句子，契约测试逐码比对。
#: `no_engine` 压过 `rule_missing`：下一步动作不同才分先后——还没跑时唯一能说的
#: 是「先跑一次调试」（跑起来才拿得到页面证据，规则空也会被真实验证）；跑过之后
#: 规则空才是主动作（#24③ 的「全局前置」语义是「规则没写，跑调试也读不出东西」）。
GAP_CODES = (
    "no_engine",  # 还没有真实引擎结果：后面的判断都无从谈起
    "render_unsettled",  # 渲染结果还没稳定：观测不完整，只提示等待/重试
    "rule_missing",  # 规则为空：跑过之后它就是第一优先
    "page_not_recorded",  # 引擎没为这一步记录页面
    "no_url",  # 引擎没请求这一步的页面，也没有可用的章节链接
    "page_fetch_missing",  # 页面没抓回来
    "webview_unsupported",  # 这一段走的 WebView 能力本机没覆盖：拿不到材料，不是规则错
    "request_condition",  # 编码/渲染/拦截类请求条件失败：换请求条件再复核
    "runtime_missing",  # 动态层 + 本机引擎，缺运行时材料
    "no_hit",  # 规则在这份页面上一条都没选中
    "fail_content",  # 取到了值但判定不达标
    "stale",  # 规则改过，旧结论不作数
    "unknown",  # 引擎暂时无法判定
)

#: `fix` 的动作种类（前端据此映射到现成事件；不认识的一律不渲染）。
#: **权威来源在 `core/agent_actions.fix_kinds`**——这里只导入，别处不再抄一份
#: （AGENTS #10：同一份清单只在一处维护，另一处留指针）。
FIX_KINDS = fix_kinds()
#: 改源时改哪儿：补规则 / 换选择器 / 按层模板 / 登录
FIX_TARGETS = ("rule", "selector", "layer", "login")
#: 唯一主动作的种类（前端按钮只认这一种输出）
PRIMARY_ACTION_KINDS = (
    "debug",    # 跑一次调试（可带 render=True 取证）
    "auto_fix", # 确定性修复请求条件
    "ai_assist",# AI 补全（mode/model 由后端决定补字段或整段替换）
    "rerun",    # 重跑调试
    "edit",     # 人工改规则
    "human",    # 需要人处理（登录/验证/模型配置/能力边界）
)
#: 取证通道（权威来源同上：`core/agent_actions.probe_kinds`）
PROBE_KINDS = probe_kinds()

#: 需要先取证取材料的缺口：本机引擎拿不到运行时材料的那些
_PROBE_GAPS = frozenset(
    (
        "no_url",
        "page_fetch_missing",
        "runtime_missing",
        "webview_unsupported",
        "unknown",
    )
)

#: 「改源就是声明这一层的取数方式」的层
_LAYER_FIX_LAYERS = frozenset(("L2", "L3", "L4"))


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _decision_gaps(context: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """按优先级排出缺口（只出码）。顺序即 `GAP_CODES`。

    事实分两层：**引擎结果**（`verdict` 非空 = 这一步真的跑过）与**引擎结果里
    的观测**（页面记录、命中数…）。引擎侧事实缺口（页面没记录 / 没有 URL /
    页面没抓回）只在有引擎结果时判——「还没跑」不是「引擎没记录」，没跑的
    时候唯一说得出口的缺口是 `no_engine`（AGENTS #12：没给的事实不当成假）。
    """
    layer = str(context.get("layer") or "")
    target = _mapping(context.get("target"))
    step = _mapping(context.get("step"))
    channel = str(context.get("channel") or "")
    engine_ran = bool(str(step.get("verdict") or "").strip())
    gaps: List[Dict[str, Any]] = []

    def add(code: str) -> None:
        gaps.append({"code": code})

    # 渲染未稳定 = 观测不完整：只提示等待/重试，绝不下「没有节点」或「要改规则」结论。
    unsettled = context.get("render_settled") is False
    rule_empty = target.get("rule_empty") is True
    if unsettled:
        add("render_unsettled")
    if rule_empty:
        add("rule_missing")
    if not engine_ran:
        add("no_engine")
    if engine_ran:
        if "page_id" in step and not str(step.get("page_id") or "").strip():
            add("page_not_recorded")
        elif "has_url" in step and step.get("has_url") is not True:
            add("no_url")
        elif "has_url" in step and context.get("page_present") is False:
            add("page_fetch_missing")
    # 请求条件类失败（解码/渲染/拦截）：判据、失败种类与证据都在
    # `core.request_conditions.classify_failure`，这里不再自己筛 detail/values。
    # 只交上下文里**已经拿到**的事实；读不到的留空（AGENTS #12）。
    from core.request_conditions import (GAP_REQUEST_CONDITION, FailureEvidence,
                                         classify_failure)

    # 拦截页是显式事实（空层 + 为什么不是站点本身）：这条上下文没有 page_layer，
    # 只能靠它把「材料不是站点」交给同一份判据。L2/L3 的「要渲染」不在这里由层码
    # 二次推断——它已经有自己的缺口 `runtime_missing`，否则两个判据会互相遮蔽。
    unsure = str(context.get("page_unsure") or "")
    page_layer = {"layer": "", "unsure": unsure} if (not layer and unsure) else None
    material_verdict = str(context.get("material_verdict") or "")
    _gap, _kind, _ev = classify_failure(FailureEvidence(
        step=dict(step),
        page_layer=page_layer,
        material_kind=str(context.get("material_kind") or ""),
        material_verdict=material_verdict,
        rendered=(context.get("page_rendered")
                  if isinstance(context.get("page_rendered"), bool) else None),
        render_reason=str(context.get("render_reason") or ""),
        step_name=str(target.get("step") or ""),
        layer=layer,
    ))
    if _gap == GAP_REQUEST_CONDITION:
        add("request_condition")
    if context.get("webview_unsupported") is True:
        # 这一段撞了本机没覆盖的 WebView 能力边界，本机引擎**跑不了**它：给取证提示，
        # 不给「改规则」。与上面同族——判据只认显式给的事实（读不到 ≠ 有，见文件头约定）
        add("webview_unsupported")
    if not unsettled:
        if (
            channel == "jvm"
            and step.get("verdict") == "unknown"
            and layer not in ("", "L1")
            and material_verdict != "readable"
        ):
            add("runtime_missing")
        if not rule_empty:
            # 取值类缺口只看引擎给的事实：取到 0 条 = 规则没选中任何节点；取到了但判不达标 =
            # 问题在内容。**`values_count` 缺失时不给这两档**——没给的事实不当成 0
            # （AGENTS #12），否则「这一步还没跑到取值」会被说成「一条都没选中」。
            verdict = str(step.get("verdict") or "")
            values_raw = step.get("values_count")
            stage_unusable = step.get("stage_usable") is False
            if verdict in ("fail", "unknown") and values_raw is not None:
                add("no_hit" if int(values_raw or 0) == 0 else "fail_content")
            elif stage_unusable:
                # `segment_usable` 说这一段没有产出可用结果（即使引擎 verdict=pass）。
                # 条数读不到时**不伪造 0**（AGENTS #12）：给 fail_content（段产出不可用），
                # 不落到 `no_hit` 那句「一条都没选中」。
                if values_raw is None:
                    add("fail_content")
                else:
                    add("no_hit" if int(values_raw or 0) == 0 else "fail_content")
    if not gaps and step.get("stale") is True:
        add("stale")
    if not gaps and step.get("verdict") == "unknown":
        add("unknown")
    # 收口排序：add() 的调用顺序跟着判据块走，不保证等于 GAP_CODES——
    # 「元组顺序就是优先级」在这里落地成事实，而不是靠调用方自觉
    order = {code: i for i, code in enumerate(GAP_CODES)}
    return sorted(gaps, key=lambda g: order.get(g["code"], len(order)))


def _first_candidate_rule(context: Mapping[str, Any]) -> str:
    candidates = context.get("candidates")
    if not isinstance(candidates, list):
        return ""
    for item in candidates:
        if isinstance(item, Mapping) and str(item.get("rule") or "").strip():
            return str(item["rule"]).strip()
    return ""


def _layer_fix(layer: str) -> Dict[str, Any]:
    if layer in _LAYER_FIX_LAYERS:
        return {"kind": "edit_rule", "target": "layer", "layer": layer}
    if layer == "L5":
        return {"kind": "edit_rule", "target": "login"}
    return {"kind": "edit_rule", "target": "selector"}


def _fix_for(
    code: str, layer: str, context: Mapping[str, Any]
) -> Optional[Dict[str, Any]]:
    if code == "rule_missing":
        return {"kind": "edit_rule", "target": "rule"}
    if code == "no_engine":
        return {"kind": "run_debug"}
    if code == "render_unsettled":
        return {"kind": "rerun"}
    if code == "runtime_missing":
        return _layer_fix(layer)
    if code == "request_condition":
        # 确定性修复：按失败种类换请求条件（charset/webView/请求头），
        # 由修复任务复核通过后才把补丁交回草稿（`backend/jobs/repair_job.py`）。
        return {"kind": "autofix"}
    if code in ("no_hit", "fail_content"):
        step = _mapping(context.get("step"))
        if (step.get("stage_usable") is False
                and str(context.get("material_verdict") or "") == "readable"):
            # 材料可读、不是请求条件/渲染/拦截缺口，但这一段没产出可用结果：
            # 规则本身要按这一段重新生成（不是继续调猜选择器）。
            return {"kind": "regenerate_stage"}
    if code == "no_hit":
        rule = _first_candidate_rule(context)
        if rule:
            return {"kind": "apply_candidate", "rule": rule}
        return {"kind": "edit_rule", "target": "selector"}
    if code in ("fail_content", "stale"):
        return {"kind": "rerun"}
    # 页面都没记到 / 规则本地跑不了：没有可改的东西，取证才是唯一动作
    return None


def _probe_for(code: str, channel: str,
               capabilities: Optional[Mapping[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """取证动作：本机引擎拿不到材料时怎么再观测一次。

    **本机渲染是 jvm 调试的一种形态**（key 上挂 `{"webView":true}`，见
    `core.debug_keys.render_key`），不是另一种调试方式：所以能力位有 ``webview_runtime``
    时给 ``{"kind":"jvm","render":True}``。不具备就不给动作——按钮点了没用等于骗人，
    原因码由调用方标 ``no_probe_channel``。
    """
    caps = capabilities if isinstance(capabilities, Mapping) else {}
    if channel == "jvm" and code in _PROBE_GAPS and caps.get("webview_runtime"):
        return {"kind": "jvm", "render": True}
    return None


def _material_supported(context: Mapping[str, Any]) -> bool:
    """这份材料能不能交给模型写规则（按材料种类与判定，不按层码）。"""
    from core.material import INTENT_CONTENT, blocked_next
    from core.page_layer import VERDICT_BLOCKED, VERDICT_NEEDS_RENDER

    material_kind = str(context.get("material_kind") or "")
    verdict = str(context.get("material_verdict") or "")
    if verdict in (VERDICT_BLOCKED, VERDICT_NEEDS_RENDER):
        return False
    return not blocked_next(material_kind, INTENT_CONTENT)


def ai_slot(context: Mapping[str, Any]) -> Dict[str, Any]:
    """AI 补足资格：只看材料，与「层判得对不对」无关。"""
    material = str(context.get("material_kind") or "")
    signals = _mapping(context.get("signals"))
    target = _mapping(context.get("target"))
    step = _mapping(context.get("step"))

    def off(reason_code: str, kind: str = "") -> Dict[str, Any]:
        return {"eligible": False, "reason_code": reason_code, "material_kind": kind}

    if context.get("render_settled") is False:
        return off("render_unsettled", material)
    if target.get("rule_empty") is True:
        return off("rule_missing")
    if signals.get("can_suggest") is False:
        return off("no_page")
    if signals.get("login_wall") is True:
        return off("login_wall", material)
    if signals.get("llm_ready") is False:
        return off("no_model", material)
    if step.get("stale") is True:
        return off("stale", material)
    if not _material_supported(context):
        return off("material_mismatch", material)
    return {"eligible": True, "reason_code": "", "material_kind": material}


def _route(context: Mapping[str, Any], model_available: bool) -> Mapping[str, Any]:
    """层策略仍由 `core/agent_router` 给（同一份，别在这儿再写一遍）。"""
    from core.agent_router import route_agent_context

    try:
        return route_agent_context(context, model_available=model_available)
    except Exception as exc:  # pragma: no cover - 只在路由自身出错时
        # 路由挂了不该带走整屏：把原因留下，让界面能说清楚（AGENTS #4）
        return {
            "action": "ask_user",
            "reason_code": "insufficient_evidence",
            "reason": "路由失败：%s：%s" % (type(exc).__name__, exc),
            "mode": "deterministic",
            "requires_model": False,
            "fallback": "",
        }


def _ai_block_reason(context: Mapping[str, Any]) -> str:
    """AI 补全当前能不能跑（返回阻塞码；空串 = 可以）。

    与 `ai_slot` 分开：`rule_missing` 是缺口不是 AI 阻塞——规则缺失正是 AI 要补的；
    这里只看材料/登录/模型/过期这些真正让模型跑不了的条件。
    """
    material = str(context.get("material_kind") or "")
    signals = _mapping(context.get("signals"))
    step = _mapping(context.get("step"))
    if context.get("render_settled") is False:
        return "render_unsettled"
    if signals.get("can_suggest") is False:
        return "no_page"
    if signals.get("login_wall") is True:
        return "login_wall"
    if signals.get("llm_ready") is False:
        return "no_model"
    if step.get("stale") is True:
        return "stale"
    if not _material_supported(context):
        return "material_mismatch"
    return ""


def _primary_action(
    context: Mapping[str, Any], gap: Optional[Mapping[str, Any]],
    fix: Optional[Mapping[str, Any]], probe: Optional[Mapping[str, Any]],
) -> Optional[Dict[str, Any]]:
    """五格 → 界面唯一主动作（前端只渲染它，不再自己组合 fix / ai / probe）。"""
    if not gap:
        return None
    code = str(gap.get("code") or "")
    fix_kind = str((fix or {}).get("kind") or "")
    target = str((fix or {}).get("target") or "")

    def make(kind: str, *, mode: str = "deterministic", uses_model: bool = False,
             replace_existing: bool = False, blocked_reason: str = "",
             render: bool = False) -> Dict[str, Any]:
        return {
            "kind": kind,
            "mode": mode,
            "uses_model": bool(uses_model),
            "replace_existing": bool(replace_existing),
            "reason_code": code,
            "target": target,
            "blocked_reason_code": blocked_reason,
            "render": bool(render),
        }

    if fix_kind == "autofix":
        return make("auto_fix")
    if fix_kind == "run_debug":
        return make("debug")
    if fix_kind == "rerun":
        return make("rerun")
    if fix_kind in ("edit_rule", "regenerate_stage", "apply_candidate"):
        block = _ai_block_reason(context)
        if not block:
            return make("ai_assist", mode="model", uses_model=True,
                        replace_existing=(fix_kind == "regenerate_stage"))
        if block == "stale":
            return make("rerun", blocked_reason=block)
        if block in ("material_mismatch", "no_page") and probe:
            return make("debug", render=bool(probe.get("render")),
                        blocked_reason=block)
        if block == "no_model":
            return make("edit", blocked_reason=block)
        if block in ("login_wall", "render_unsettled", "material_mismatch", "no_page"):
            return make("human", blocked_reason=block)
        return make("edit", blocked_reason=block)
    if probe:
        return make("debug", render=bool(probe.get("render")))
    if code in ("stale", "render_unsettled"):
        return make("rerun")
    return make("human", blocked_reason=code)


def build_plan(
    context: Mapping[str, Any] | None,
    *,
    model_available: bool = False,
    routed: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """五格决策：现状 / 解决 / 取证 / AI 补足。

    `routed` 可传已算好的 `route_agent_context` 结果——同一个上下文只路由一次。
    """
    context = context if isinstance(context, Mapping) else {}
    layer = str(context.get("layer") or "").strip().upper()
    gaps = _decision_gaps(context)
    gap = gaps[0] if gaps else None
    channel = str(context.get("channel") or "")
    route = routed if isinstance(routed, Mapping) else _route(context, model_available)
    target = _mapping(context.get("target"))
    probe = _probe_for(gap["code"], channel, context.get("capabilities")) if gap else None
    probe_reason = ""
    if gap and probe is None and channel == "jvm" and gap["code"] in _PROBE_GAPS:
        # 本机取证能力不具备：不给点了没用的按钮，把原因交给界面取词（AGENTS #4）。
        probe_reason = "no_probe_channel"
    fix = _fix_for(gap["code"], layer, context) if gap else None
    ai = ai_slot(context)
    primary_action = _primary_action(context, gap, fix, probe)
    return {
        "layer": layer,
        "target": {
            "step": str(target.get("step") or ""),
            "want": str(target.get("want") or ""),
        },
        "gap": gap,
        "deferred_gaps": gaps[1:],
        "primary_action": primary_action,
        "fix": fix,
        "probe": probe,
        "probe_reason": probe_reason,
        "ai": ai,
        "action": str(route.get("action") or ""),
        "reason_code": str(route.get("reason_code") or ""),
        "reason": str(route.get("reason") or ""),
        "mode": str(route.get("mode") or ""),
        "requires_model": bool(route.get("requires_model")),
        "fallback": str(route.get("fallback") or ""),
        "verification": route.get("verification")
        or {"required": True, "method": "user"},
        "evidence_refs": [
            str(item.get("id"))
            for item in (context.get("evidence_refs") or [])
            if isinstance(item, Mapping) and item.get("id")
        ],
    }
