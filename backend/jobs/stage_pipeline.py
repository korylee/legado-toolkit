# -*- coding: utf-8 -*-
"""阶段材料与填充的共用层：两个 job（生成 / 调试 AI 补全）共用这一份判据。

- :class:`StageMaterial`：一段的上下文（源、地址、材料、事实、渲染状态）；
- :class:`StageFill`：一段的结论（规则、是否已验、原因、是否需要 webView）；
- :func:`read_material`：取材料 + 拦截判据 + 材料事实（生成/调试同一套）；
- :func:`probe_render`：失败驱动的一次渲染探测（静态材料没产出可用结果才调用）；
- :func:`plan_stage`：确定性候选 → 模型 → A′ → 材料事实（两条 job 同一套）。

job 只保留「材料从哪来」和「要不要落源/复跑」；本模块不导入具体 job 的模块。
"""
from __future__ import annotations

import asyncio
import copy
import json
import pathlib
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from backend.jobs import run_events
from core.debug_result import page_of, step_of
from core.quality import content_placeholder_reason, segment_usable
from core.urls import toc_url_looks_like_chapter



class StageFill(NamedTuple):
    """一段补全的结果。

    **用名字取，不靠位置数**：字段会继续增加；位置元组让调用方只能靠顺序记忆。

    ``blocked``：空串 = 正常；``interstitial`` = 这一段的材料是拦截页，
    **本段没让模型写任何规则**。主循环据此落源级过验证规则再重跑。
    """

    result: Dict[str, Any]
    rows: List[Dict[str, Any]]
    reason: str = ""
    verified: bool = False
    blocked: str = ""
    #: 这一段的规则是**在渲染后的材料**上写出来的 → App 里必须挂 webView 才成立。
    needs_webview: bool = False
    #: toc 候选只是暂定，等正文段确认；正文通过后由 job 改回 False。
    provisional: bool = False
    #: toc 其余已通过引擎的候选规则（正文失败时回退）。
    alternatives: Tuple[List[Dict[str, Any]], ...] = ()
    #: 这一轮模型调用的预算/停止原因（`core.agent_loop` 的 `budget`；确定性路径为空）。
    budget: Optional[Dict[str, Any]] = None


class StageMaterial(NamedTuple):
    """一段补全的**全部上下文**：调用方给的条件 + 读出来的材料。"""

    source: Dict[str, Any]
    url: str
    stage: str
    timeout: int
    job_id: str
    run_dir: pathlib.Path
    rejected: Optional[List[Dict[str, Any]]]
    result: Dict[str, Any]
    result2: Dict[str, Any]
    html: str
    base_url: str
    kind: str
    structured: Dict[str, Any]
    runtime: Dict[str, Any]
    facts: Dict[str, Any]
    page_stats: Any
    blocked: str = ""
    #: 材料是渲染后的（kind / page.rendered 已是渲染事实）——下游的规则落源要挂 webView。
    rendered: bool = False
    #: 渲染完成了但侧车判**未稳定**（页面还未安静）——用的是填充中的快照。
    render_unsettled: bool = False
    #: 未稳定时侧车交回的「最后一次变化」类目与已静止时长（诊断用）。
    render_settle_reason: str = ""
    render_settle_idle_ms: Optional[int] = None
    #: 调用方带来的**另一本书页** HTML（跨页证据）。只有生成链有书单，单页补全为空。
    #: 它只用来**否决**「只在这一页成立」的列表选择器，规划层自己不抓网络。
    guard_html: str = ""


_Stage = StageMaterial


async def read_material(source: Dict[str, Any], url: str, stage: str, timeout: int,
                        job_id: str, run_dir: pathlib.Path,
                        rejected: Optional[List[Dict[str, Any]]] = None,
                        *, result: Optional[Dict[str, Any]] = None,
                        guard_html: str = "",
                        cookie: str = "", proxy: str = "") -> StageMaterial:
    """取这一段的结果与材料，并判「这份材料是不是站点的正常数据」。

    拦截（`blocked` 非空）就直接交回：命中任一路判据都不让模型按这份材料写选择器
    ——写出来的只会指向拦截页自己的字段。

    ``result`` 已给（调试 job 已有现成结果）时不再重跑；否则自己调一次单步调试。
    **这里不做渲染升级**：静态材料没产出可用阶段结果时由调用方走 :func:`probe_render`
    做一次失败驱动的渲染探测。
    """
    from backend.jobs.debug_materials import debug_step_material, step_health
    from core.material import MATERIAL_WEBJS_OUTPUT, MATERIAL_RENDERED_DOM
    from core.page_layer import material_facts
    inputs = dict(source=source, url=url, stage=stage, timeout=timeout,
                  job_id=job_id, run_dir=run_dir, rejected=rejected,
                  guard_html=guard_html)

    def _stage(**kw: Any) -> StageMaterial:
        return StageMaterial(**inputs, **kw)

    if result is None:
        result = await _debug_once(source, url, stage, timeout, job_id, run_dir,
                                   cookie=cookie, proxy=proxy)
    if result.get("error") and not result.get("steps"):
        raise RuntimeError(str(result["error"]))
    step = step_of(result, stage, {})
    page = page_of(result, step, {})
    if not str(page.get("html") or "").strip():
        detail = str(step.get("detail") or step.get("reason") or "").strip()
        if detail:
            raise RuntimeError(detail)
    # 材料从一个**伪任务行**里取：`debug_step_material` 收的是 jobs 行，这里直接喂结果体
    html, base_url, result2, kind, structured, runtime = debug_step_material(
        {"id": job_id, "result_json": json.dumps(result, ensure_ascii=False)}, job_id, stage)
    base = _stage(result=result, result2=result2, html=html, base_url=base_url,
                  kind=kind, structured=structured, runtime=runtime,
                  facts={}, page_stats=None)
    # 判材料：**确定性、不问模型**。词表只认已知站且会误伤正常页，
    # 裸 HTTP 403 也常是死页——所以只认高精度信号：反爬词 / 浏览器错误页 / 有密码框。
    blocked = ""
    if str((step_health({"steps": [step], "pages": [page]}) or {}).get(stage) or "") == "interstitial":
        blocked = "interstitial"
    from core.quality import blocked_material_reason

    blocked_why = blocked_material_reason(html)
    if blocked_why:
        blocked = "interstitial"
        run_events.append_state(run_dir, "material", "blocked", stage=stage,
                                material_len=len(html), reason=blocked_why[:120])
    if blocked:
        return base._replace(blocked=blocked)
    step_row = step_of(result2, stage, {})
    page = page_of(result2, step_row, {})
    facts = material_facts(page.get("page_layer"), kind)
    stats = (page.get("page_layer") or {}).get("stats")
    rendered = (kind in (MATERIAL_RENDERED_DOM, MATERIAL_WEBJS_OUTPUT)
                or page.get("rendered") is True)
    settled = page.get("render_settled")
    idle = page.get("settle_idle_ms")
    return base._replace(
        facts=facts, page_stats=stats, rendered=bool(rendered),
        render_unsettled=bool(rendered and settled is False),
        render_settle_reason=str(page.get("settle_reason") or ""),
        render_settle_idle_ms=(int(idle) if isinstance(idle, int)
                              and not isinstance(idle, bool) else None))


def _rendered_material(st: StageMaterial, up: Dict[str, Any]) -> StageMaterial:
    """把渲染探测拿到的材料换进阶段上下文（唯一一份转换）。"""
    from core.debug_keys import render_key
    from core.page_layer import material_facts

    rkind = str(up.get("kind") or "")
    rpage = up.get("page") or {}
    rfacts = material_facts(rpage.get("page_layer"), rkind)
    base_for_key = str(up.get("base_url") or st.url or "")
    try:
        rkey = render_key(st.stage, base_for_key)
    except ValueError:
        rkey = str(st.url)
    settled = up.get("settled")
    idle = up.get("settle_idle_ms")
    result = up.get("result") or st.result
    return st._replace(
        url=rkey,
        html=str(up.get("html") or ""),
        base_url=str(up.get("base_url") or ""),
        kind=rkind,
        result=result,
        result2=result,
        structured=up.get("structured") or {},
        runtime=up.get("runtime") or {},
        facts=rfacts,
        page_stats=(rpage.get("page_layer") or {}).get("stats"),
        rendered=True,
        render_unsettled=(settled is False),
        render_settle_reason=str(up.get("settle_reason") or ""),
        render_settle_idle_ms=(int(idle) if isinstance(idle, int)
                              and not isinstance(idle, bool) else None),
    )


async def probe_render(st: StageMaterial, result: Optional[Dict[str, Any]] = None, *,
                       source: Optional[Dict[str, Any]] = None,
                       cookie: str = "", proxy: str = "") -> Optional[StageMaterial]:
    """失败驱动的**一次**渲染探测：静态材料没产出可用结果后调用。

    条件与原因由 `debug_materials.render_step` / `render_eligibility` 一处判：
    页面存在、未被拦截、有页面地址、尚未渲染；每段调用方只调一次，不递归不重试。
    成功返回替换后的 :class:`StageMaterial`；不可渲染时返回 ``None``（原因已进事件）。
    """
    from backend.jobs.debug_materials import render_step

    current = result if isinstance(result, dict) and result else st.result
    src = source if isinstance(source, dict) and source else st.source
    pseudo = {"id": st.job_id,
              "payload": json.dumps({"source": src}, ensure_ascii=False),
              "result_json": json.dumps(current, ensure_ascii=False)}
    ro = await asyncio.to_thread(
        render_step, pseudo, st.job_id, st.stage,
        timeout=st.timeout, cookie=cookie, proxy=proxy,
        engine_dir=st.run_dir / "render", run_dir=st.run_dir)
    if ro.status != "upgraded" or not ro.material:
        return None
    return _rendered_material(st, ro.material)


def _rejected_evidence(stage: str, rows: List[Dict[str, Any]],
                       result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """上一轮**试过但结果不对**的规则，连同引擎实际取到了什么。

    重试时把这份东西交给模型：否则第二轮发出去的提示词与第一轮**逐字相同**，
    等于把同一个问题再赌一次运气。带上「`.nav .a1` 取到的是首页」这种事实，
    模型才有依据换方向——这不是给它加历史，是给它一个**负样本**。
    """
    step = step_of(result, stage, {})
    structured = step.get("structured") or {}
    items = structured.get("items") or structured.get("chapter_list") or []
    samples: List[str] = []
    for row in items[:4]:
        got = str((row.get("name") or row.get("chapter_name") or "")
                  if isinstance(row, dict) else row or "").strip()
        if got:
            samples.append(got[:24])
    return [{"rule": str(r.get("rule") or ""), "count": structured.get("total"),
             "samples": samples} for r in rows if r.get("rule")]



def _apply_rules(source: Dict[str, Any], stage: str,
                 fields: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把这一轮接受的规则写进源（返回**新的一份**，不改入参）。

    落点只有一份：`core.autofill.FIELD_RULE_PATH`（前端那份是它的镜像，等接前端时
    改成从接口取）。**没有落点的字段不写**——宁可少写一格，也不猜一个看起来对的位置：
    写进一个存在但没人读的键，界面显示「已生成」而引擎取不到。
    """
    from core.autofill import normalize_field_rule, rule_path

    out = copy.deepcopy(source)
    for row in fields:
        field = str(row.get("field") or "")
        rule = normalize_field_rule(field, row.get("rule"))
        path = rule_path(stage, field)
        if not (rule and path):
            continue
        group, _, key = path.partition(".")
        if not key:
            continue
        out.setdefault(group, {})[key] = rule
    return out



async def _debug_once(source: Dict[str, Any], url: str, stage: str, timeout: int,
                      job_id: str, run_dir: pathlib.Path,
                      cookie: str = "", proxy: str = "") -> Dict[str, Any]:
    """跑一次单步调试，返回它的结果体（`steps` / `pages` / `structured`）。

    直接调 `core.jvm_debug.run_jvm_debug`（它内部自己排队、自己等结果），不经过
    `jobs` 表：这个任务本身就是编排层，再为每一段建一个子任务会让观测流变成三层，
    而用户要看的是**这一次生成**的进度。
    """
    from core import jvm_debug

    run_events.append_state(run_dir, 'stage', 'debugging', stage=stage, url=url)
    t0 = time.monotonic()
    from backend.jobs.engine_verify import engine_proxy
    from core.proxy_policy import retry_proxy, transport_failure

    # 这次**实际用的**代理只算一次：后面的「要不要切代理重试」必须看它，
    # 不能重算（重算会读到可达性缓存，也可能与这次请求用的值不同）。
    explicit_proxy = str(proxy or "").strip()
    proxy_used = engine_proxy(explicit_proxy, source=source)
    out = await asyncio.to_thread(
        jvm_debug.run_jvm_debug, copy.deepcopy(source), url,
        timeout=timeout, cookie=str(cookie or ""), keep_run_dir=False,
        job_id=("%s-%s" % (job_id, stage)), proxy=proxy_used)
    # 直连那次失败**可能**只是传输层问题：新源还没有健康（群组没判过），按判据只能直连，
    # 但它其实需要代理。结果说网络不通时拿代理再试一次——不靠预知，靠结果自纠；
    # 代理不可用就如实返回，不伪造通过。
    # **失败可能写在 step.detail 里**（引擎把单步失败记在步上，`out["error"]` 常是空），
    # 只查 `out["error"]` 会漏掉「直连超时」这种最常见的形态（实测 2026-11-08 包子）。
    step = step_of(out, stage, {})
    engine_error = str(out.get("error") or "") or str(step.get("detail") or "")
    # 用户在设置里关掉代理就是全不走：重试也不能偷偷用（`retry_proxy` 一处判）。
    alt = "" if explicit_proxy else (
        retry_proxy() if transport_failure(engine_error) and not proxy_used else "")
    if alt:
        run_events.append_state(run_dir, 'stage', 'debug_retry', stage=stage, reason=str(out.get("error"))[:120], proxy=alt)
        out = await asyncio.to_thread(
            jvm_debug.run_jvm_debug, copy.deepcopy(source), url,
            timeout=timeout, cookie=str(cookie or ""), keep_run_dir=False,
            job_id=("%s-%s-p" % (job_id, stage)), proxy=alt)
    from core import request_context
    ident = request_context.request_identity_from_result(source, stage, out)
    run_events.append_state(run_dir, 'stage', 'debugged', stage=stage,
                            cost_sec=round(time.monotonic() - t0, 1),
                            request=ident.payload())
    return out if isinstance(out, dict) else {}



def _entry_facts(stage: str, out: Dict[str, Any], cand: Dict[str, Any],
                 keyword: str = "") -> Dict[str, Any]:
    """从**引擎实际取到的条目**里提搜索证据：条数、样例、关键词命中。

    关键词命中只是**证据**，不再是硬判据；toc 的正确性交给正文段确认。
    """
    step = step_of(out, stage, {})
    structured = step.get("structured") or {}
    entries = (structured.get("items") if stage == "search"
               else (structured.get("chapters") or structured.get("chapter_list"))) or []
    names: List[str] = []
    urls: List[str] = []
    for row in entries:
        if not isinstance(row, dict):
            continue
        names.append(str(row.get("name") or row.get("chapter_name") or ""))
        urls.append(str(row.get("book_url") or row.get("chapter_url") or ""))
    want = "".join(str(keyword or "").split()).casefold()
    hits = (sum(1 for n in names if want and want in "".join(n.split()).casefold())
            / len(names)) if names else 0.0
    list_key = "book_list" if stage == "search" else "chapter_list"
    return {"selector": str((cand.get("rules") or {}).get(list_key) or ""),
            "items": len(entries),
            "samples": [{"name": n[:24], "url": u[:60]}
                        for n, u in zip(names, urls)][:3],
            "keyword_hits": round(hits, 2)}



def _strong_search_evidence(facts: Dict[str, Any]) -> bool:
    """搜索段：条目几乎全含搜索词时可直接拍板。toc 不再走这里。"""
    return int(facts.get("items") or 0) >= 2 and float(facts.get("keyword_hits") or 0) >= 0.5



def _stage_failure(rows: List[Dict[str, Any]], why: str) -> Tuple[str, bool, List[str]]:
    """失败原因：把「**未验**」与「**验不过**」分开（AGENTS #4：原因要走到用户眼前）。

    - 未验：规则已产出、但标了 `pending_engine`（快验不可用/预算用尽），引擎还没复核；
    - 验不过：引擎跑过、结论不合格。
    """
    rule_rows = [r for r in rows if r.get("rule")]
    pending = [r for r in rule_rows if r.get("pending_engine")]
    unverified = bool(pending) and len(pending) == len(rule_rows)
    fail_codes = [str(r.get("fail_code")) for r in rows if r.get("fail_code")]
    head = "未验证（规则已落、待引擎复核）" if unverified else "验不过"
    return (("%s：%s" % (head, why)) if why else head), unverified, fail_codes


#: 字段终态码 —— **唯一出处**（AGENTS #24：后端出码，取词在消费侧）。
#: 界面原样显示这五个词，不再自己推断、不再拼文案。
TERMINAL_STATES = {
    # 快验通过 ≠ 引擎验收（AGENTS #3）：模型提议只要没跑过引擎，一律未验。
    "accepted": "unverified",
    "pending_engine": "unverified",
    "need_material": "blocked",
    "no_candidate": "empty",
    "shape_wrong": "empty",
    "model_unavailable": "no_rule",
}


def mark_engine(rows: List[Dict[str, Any]], *, state: str = "",
                count: Optional[int] = None, count_field: str = "") -> List[Dict[str, Any]]:
    """只有**真跑过引擎**的验收点能调它：给行打上 `engine_ok`（以及实测条数）。"""
    for r in rows:
        if not str(r.get("rule") or "").strip():
            continue
        r["engine_ok"] = True
        if state:
            r["state"] = state
        # 条数只属于「列表那条规则」：同候选的 chapter_name/url 不该跟着报 N 条。
        if count is not None and (not count_field
                                  or str(r.get("field") or "") == count_field):
            r["count"] = int(count)
    return rows


def _inherit_url_options(fill: StageFill, st: "_Stage") -> StageFill:
    """URL 字段的规则**继承源里原有的选项**（`##$##,{"webView":true}` 之类）。

    候选/模型只提议选择器（`a@href`）。选项属于源的请求策略，落源时必须保留——
    否则 `webView` 被抹掉，正文规则（`webJs` + `@js:result`）拿到整页 HTML。
    落点由 `core.autofill.rule_path` 给（唯一一份），这里只做「新规则 + 旧选项」的合并。
    """
    from core.autofill import rule_path
    from core.urls import inherit_rule_options

    source = st.source if isinstance(st.source, dict) else {}

    def fix(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for row in rows:
            path = rule_path(st.stage, str(row.get("field") or ""))
            group, _, key = path.partition(".")
            holder = source.get(group) if group else None
            old = (holder or {}).get(key) if isinstance(holder, dict) else ""
            rule = row.get("rule")
            if old and rule:
                merged = inherit_rule_options(rule, old)
                if merged and merged != rule:
                    row = {**row, "rule": merged}
            out.append(row)
        return out

    alternatives = tuple(fix(list(alt)) for alt in (fill.alternatives or ()))
    return fill._replace(rows=fix(list(fill.rows)), alternatives=alternatives)


def field_states(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把补全产出的行折成**结果体字段行**：`{field, rule, state[, count]}`。

    证据只认引擎：`engine_ok` 只由 `mark_engine`（真跑过引擎的验收点）打上；
    `count` 只在该规则能数条目时给。状态取五个之一：
    `verified`（引擎验过、取到条目）/ `empty`（引擎验过、0 条）/
    `unverified`（规则已落、没跑过引擎）/ `no_rule`（没生成出规则）/
    `blocked`（材料不够，写不了）。
    """
    out: List[Dict[str, Any]] = []
    for r in rows or []:
        rule = str(r.get("rule") or "")
        count = r.get("count")
        if str(r.get("state") or ""):
            state = str(r["state"])
        elif r.get("fail_code") == "need_material" or r.get("needs_material"):
            state = "blocked"
        elif not rule:
            state = "no_rule"
        elif r.get("pending_engine") or not r.get("engine_ok"):
            state = "unverified"
        elif count is not None and int(count) <= 0:
            state = "empty"
        else:
            state = "verified"
        row: Dict[str, Any] = {"field": str(r.get("field") or ""), "rule": rule,
                               "state": state}
        if str(r.get("why") or ""):
            row["why"] = str(r["why"])
        if count is not None and state in ("verified", "empty"):
            row["count"] = int(count)
        out.append(row)
    return out



def _weak_search_evidence(facts: Dict[str, Any]) -> bool:
    """搜索段：书名一半以上不含搜索词时，多半选中了导航/页脚。toc 不在这里判。"""
    return int(facts.get("items") or 0) >= 1 and float(facts.get("keyword_hits") or 0) < 0.5


#: 写 `loginCheckJs` 的提示词。**要点是给出可执行的条件，而不是只摆一份样例材料**：
#: 只给样例时模型会拿样例当模板写全等比较，而真实响应极少与样例逐字相同，条件永不成立。
#: **写法照库里真实源的样子**（`m.duswx.com` 那族）：`loginCheckJs` 求值取**最后一个
#: 表达式的值**，**不能写 `return`**——顶层 return 在 Rhino 脚本里非法。
_LOGIN_CHECK_RULES = """写法要求（每条都踩过坑）：
1. 第一行取正文：`var body = result.body();`
   —— **必须加括号**：Rhino 里 Kotlin 的 getter 暴露成函数，写 `result.body` 得到的是方法本身。
2. 判断这份响应是不是验证页：**看正文里有没有错误标记**（例如 `body.indexOf("challenge_required") >= 0`）。
   —— 不要拿整段 body 与样例做全等比较，响应极少逐字相同。
3. 是验证页时依次做四件事（**照抄库里真实源的形状**，见 `m.duswx.com` / `m.duzhige.com`）：
     cookie.removeCookie(source.bookSourceUrl);
     var url = result.url();
     java.startBrowserAwait(url, "验证");
     result = java.connect(url);
   —— 重点是最后那句 **`java.connect(url)` 自己重新请求一次**：过完验证后 cookie 才生效，
   必须重取才拿得到真页面。**不要依赖 `startBrowserAwait` 的第三个参数自动重取**。
4. **最后一行单独写 `result;`**——这是本字段的返回值（求值取最后一个表达式的值）。
   **绝对不要写 `return`**：顶层 return 在 Rhino 脚本里非法，会报 invalid return。"""



async def _probe_candidate(st: _Stage, rows: List[Dict[str, Any]], probe_url: str,
                           *, rule: str = "") -> Tuple[Dict[str, Any], bool, str]:
    """把一条候选规则落到源上、起跑、交引擎验——**候选必须逐条验，不由模型自证**。

    列表段与正文段共用这一份；`rule` 只有正文段传（`segment_usable` 靠它判正文形态）。
    """
    probe = _apply_rules(copy.deepcopy(st.source), st.stage, rows)
    out = await _debug_once(probe, probe_url, st.stage, st.timeout, st.job_id, st.run_dir)
    ok, why = segment_usable(
        st.stage, out, str(st.source.get("bookSourceUrl") or ""),
        source_type=int(st.source.get("bookSourceType") or 0), rule=rule)
    return out, bool(ok), str(why or "")


def _content_probe_url(st: _Stage, has_webjs: bool) -> Tuple[str, str]:
    """正文步探针地址：条件只从 core.request_context 取（debug/verify/apply 同一份）。

    裸地址会被 App 当书 URL（@js:result 不执行）；源里这步带 webView 或用了 webJs
    时，探针必须同样挂 webView，否则「验过」的是另一份材料（JSON vs HTML）。
    """
    from core import request_context

    ctx = request_context.effective_request(
        st.stage, st.source, rendered=st.rendered,
        url=st.url, base_url=st.base_url, has_webjs=has_webjs)
    return ctx.key, ctx.error


def _mark_content_failed(rows: List[Dict[str, Any]], why: str) -> None:
    """把正文相关行判失败：清规则文本（不落已知不可用的规则），标 content_shape。"""
    for r in rows:
        if not r or r.get("field") not in ("content", "webJs"):
            continue
        r["rule"] = ""
        r["ai_failed"] = True
        r["fail_code"] = "content_shape"
        r["reason"] = str(why or "正文不可读")


def _probe_images_for(source, base_url, stage, out, facts=None):
    """图片源正文：抽出实际 <img src> 交给 image_probe（只作事实，不在这里判坏）。"""
    from core.content_images import content_image_urls

    if int((source or {}).get("bookSourceType") or 0) != 2:
        return None
    structured = (step_of(out, stage, {}) or {}).get("structured") or {}
    text = str(structured.get("content") or "")
    urls = content_image_urls(text)
    if not urls:
        return None
    from core.image_probe import probe_source_images

    return probe_source_images(source, urls, page_url=base_url or "", facts=facts)


def _probe_content_images(st: _Stage, out: Dict[str, Any]):
    return _probe_images_for(st.source, st.base_url or str(st.url), st.stage, out, st.facts)


def _content_outcome(probe, webjs, content, *, shape_verified: bool = False) -> Dict[str, Any]:
    if probe is None:
        return {"status": "usable", "why": "引擎验收通过", "required_header": {}}
    fact = probe.fact
    outcome = {"status": fact.verdict, "why": fact.note,
               "required_header": dict(fact.required_header),
               "img_probe": {"verdict": fact.verdict, "note": fact.note,
                             "required_header": dict(fact.required_header),
                             "evidence": fact.evidence[:6]}}
    if fact.verdict == "usable" and fact.required_header:
        if probe.header_error:
            outcome["header_error"] = probe.header_error
        elif probe.merged_header:
            outcome["merged_header"] = probe.merged_header
    # unverifiable 是“本机打不开图片”，不是“规则形状未验”。
    # 规则形状已由引擎验过时，保留 accepted；图片可达性单独作为 warning。
    if fact.verdict == "unverifiable" and not shape_verified:
        for r in (webjs, content):
            if r is not None:
                r["pending_engine"] = True
    return outcome


def content_outcome_for(source, base_url, stage, out, facts=None, *,
                        shape_verified: bool = False) -> Dict[str, Any]:
    """给生成链/其它调用方用：**只做图片能力探测**并归一为 outcome（不跑引擎）。

    ``shape_verified`` 是调用方对这轮的**声明**：引擎已经验过规则形状时才传 True；
    本函数自己不跑引擎，不能替调用方假设。传 False 时图片不可达会把规则标成
    `pending_engine`（未验证），而不是悄悄当成已验过。
    """
    return _content_outcome(_probe_images_for(source, base_url, stage, out, facts), None, None,
                            shape_verified=bool(shape_verified))


async def verify_content_step(st: _Stage, rows: List[Dict[str, Any]], *,
                              pre_ok: bool = False, out: Optional[Dict[str, Any]] = None
                              ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """正文验收三态：usable / unverifiable / failed。pre_ok=True 表示引擎已验过、不再重跑。"""
    content = next((r for r in rows if r.get("field") == "content" and r.get("rule")), None)
    if not content:
        return rows, {"status": "absent", "why": "没有可验的 content 规则", "required_header": {}}
    webjs = next((r for r in rows if r.get("field") == "webJs" and r.get("rule")), None)
    if pre_ok and out is not None:
        mark_engine([r for r in (webjs, content) if r is not None])
        return rows, _content_outcome(_probe_content_images(st, out), webjs, content,
                                      shape_verified=True)
    probe_url, opt_why = _content_probe_url(st, bool(webjs))
    if opt_why:
        return rows, {"status": "failed", "why": opt_why, "required_header": {}}
    probe_rows = [{"field": "content", "rule": str(content["rule"])}]
    if webjs:
        probe_rows.insert(0, {"field": "webJs", "rule": str(webjs["rule"])})
    out, ok, why = await _probe_candidate(st, probe_rows, probe_url, rule=str(content["rule"]))
    if not ok:
        _mark_content_failed([webjs, content], why)
        mark_engine([r for r in (webjs, content) if r is not None], state="empty")
        run_events.append_state(st.run_dir, 'candidate', 'skipped', stage=st.stage,
                                reason="正文验收不过：%s" % str(why or "")[:120])
        return rows, {"status": "failed", "why": str(why or ""), "required_header": {}}
    mark_engine([r for r in (webjs, content) if r is not None])
    return rows, _content_outcome(_probe_content_images(st, out), webjs, content,
                                  shape_verified=True)


async def _probe_list_candidates(st: _Stage, *, stop_on_strong: bool = False,
                                candidates: Optional[List[Dict[str, Any]]] = None):
    """列表候选逐条交引擎验；返回 (通过项, 命中的强证据项)。

    ``candidates`` 给定时用它（目录段要先过「换一本书还成立吗」的守卫，再交引擎）。
    """
    from core.repair.list_candidates import list_candidates

    stage, run_dir = st.stage, st.run_dir
    kw = str(st.url) if stage == "search" else ""
    passed: List[Dict[str, Any]] = []
    pool = candidates if candidates is not None else list_candidates(stage, st.html, keyword=kw)
    for cand in pool[:2]:
        rows = [{"field": k, "rule": v, "why": cand["why"]}
                for k, v in cand["rules"].items()]
        probe_out, ok, _why = await _probe_candidate(st, rows, st.url)
        facts = _entry_facts(stage, probe_out, cand, keyword=kw)
        run_events.append_state(run_dir, 'candidate', 'tried', stage=stage, selector=facts["selector"][:60], items=facts["items"], ok=bool(ok), keyword_hits=facts["keyword_hits"])
        if not ok:
            continue
        list_key = "book_list" if stage == "search" else "chapter_list"
        mark_engine(rows, count=int(facts.get("items") or 0), count_field=list_key)
        passed.append({"cand": cand, "rows": rows, "out": probe_out,
                       "facts": facts})
        if stop_on_strong and _strong_search_evidence(facts):
            return passed, passed[-1]
    return passed, None




async def _fill_toc(st: _Stage) -> Optional[StageFill]:
    """目录：候选顺序先试，正文失败再回退其余候选。"""
    from core.repair.list_candidates import (css_holds_on, data_criterion_rule,
                                            list_candidates)

    cands = list_candidates("toc", st.html)
    # 跨页证据由**调用方**带进来（只有生成链有书单）：这里只做纯判断，不抓网络。
    if cands and st.guard_html:
        shaped: List[Dict[str, Any]] = []
        for cand in cands:
            if css_holds_on(st.guard_html, cand.get("rules") or {}):
                shaped.append(cand)
                continue
            from core.repair.dom import shape_selector
            from bs4 import BeautifulSoup

            rule = str((cand.get("rules") or {}).get("chapter_list") or "")
            container = rule.partition(" > ")[0]
            el = (BeautifulSoup(st.html, "html.parser").select_one(container)
                  if container else None)
            shape = shape_selector(el) if el is not None else ""
            if not shape:
                continue
            shaped.append({**cand,
                           "rules": {**(cand.get("rules") or {}),
                                     "chapter_list": data_criterion_rule(shape)},
                           "why": "%s；换一本书站不住，改用按数据取最完整容器" % cand.get("why")})
            run_events.append_state(st.run_dir, 'candidate', 'fallback', stage=st.stage,
                                    reason="目录容器换书不成立，改用数据判据")
        seen = set()
        cands = []
        for cand in shaped:
            text = str((cand.get("rules") or {}).get("chapter_list") or "")
            if text in seen:
                continue
            seen.add(text)
            cands.append(cand)
    passed, _ = await _probe_list_candidates(st, candidates=cands)
    if not passed:
        return None
    alternatives = tuple(p["rows"] for p in passed[1:])
    run_events.append_state(st.run_dir, 'candidate', 'provisional', stage=st.stage,
                            index=1, options=len(passed),
                            alternatives=len(alternatives))
    return StageFill(passed[0]["out"], passed[0]["rows"], verified=True,
                     provisional=True, alternatives=alternatives)


async def _fill_search(st: _Stage) -> Optional[StageFill]:
    """搜索：条目命中搜索词时可直接拍板，否则交给裁决或按命中率回退。"""
    from core.repair.arbiter import pick_search_entries

    passed, strong = await _probe_list_candidates(st, stop_on_strong=True)
    if strong is not None:
        run_events.append_state(st.run_dir, 'candidate', 'strong',
                                stage=st.stage, items=strong["facts"]["items"])
        return StageFill(strong["out"], strong["rows"], verified=True)
    if len(passed) == 1:
        facts = passed[0]["facts"]
        if _weak_search_evidence(facts):
            run_events.append_state(st.run_dir, 'candidate', 'weak', stage=st.stage,
                                    items=facts["items"], keyword_hits=facts["keyword_hits"])
        else:
            run_events.append_state(st.run_dir, 'candidate', 'accepted',
                                    stage=st.stage, index=1, options=1)
            return StageFill(passed[0]["out"], passed[0]["rows"], verified=True)
    if len(passed) > 1:
        kw = str(st.url)
        pick = await pick_search_entries([p["facts"] for p in passed], keyword=kw)
        if pick is not None and 0 <= pick < len(passed):
            run_events.append_state(st.run_dir, 'candidate', 'accepted',
                                    stage=st.stage, index=pick + 1, options=len(passed))
            return StageFill(passed[pick]["out"], passed[pick]["rows"], verified=True)
        pick = max(range(len(passed)),
                   key=lambda i: passed[i]["facts"].get("keyword_hits") or 0)
        run_events.append_state(st.run_dir, 'candidate', 'fallback',
                                stage=st.stage, reason="裁决不可用（超时/解析失败）",
                                index=pick + 1, options=len(passed))
        return StageFill(passed[pick]["out"], passed[pick]["rows"], verified=True)
    return None


async def _fill_list(st: _Stage) -> Optional[StageFill]:
    """列表段入口：search 走裁决，toc 走正文确认。"""
    if st.stage == "toc":
        return await _fill_toc(st)
    return await _fill_search(st)



async def _fill_content(st: _Stage) -> Optional[StageFill]:
    """正文候选：静态形态优先、接口发现次之。**候选逐条交引擎验**，单条通过零模型；
    多条通过时由 agent 在**验过的候选**里选，选不出来按结构排序回退并标注。

    ``None`` = 没有可落源的候选，调用方继续走模型补全。
    """
    from core.fetch import fetch as _fetch
    from core.proxy_policy import proxy_for_source
    from core.repair.arbiter import pick_content
    from core.repair.content_shapes import candidates as content_candidates

    stage, run_dir = st.stage, st.run_dir
    raw_url = str(st.url)[2:] if str(st.url).startswith("--") else str(st.url)
    proxy = proxy_for_source(source=st.source)

    def _fetch_js(u, _proxy=proxy):
        return _fetch(u, timeout=15, proxy=_proxy)

    tried = {str(e.get("rule") or "") for e in (st.rejected or [])}
    passed: List[Dict[str, Any]] = []
    # 只有「材料确为 json_body、且源里这一步不走 webView/渲染」才用 JSON 解析候选；
    # 否则 JSON 解析规则在保存后的源上会拿到 HTML（实测漫画团：Unexpected token <）。
    from core import request_context

    json_ok = request_context.json_candidate_allowed(
        st.kind, st.source, st.stage, rendered=st.rendered)
    cand_list = content_candidates(st.html, raw_url, fetch_js=_fetch_js,
                                   runtime=st.runtime, json_ok=json_ok)
    for cand in cand_list[:2]:
        if str(cand.get("content") or "") in tried:
            continue
        if content_placeholder_reason(st.html, cand.get("content")):
            continue
        rows = [{"field": "content", "rule": cand["content"],
                 "why": cand.get("why") or ""}]
        if cand.get("webJs"):
            rows.insert(0, {"field": "webJs", "rule": cand["webJs"],
                            "why": cand.get("why") or ""})
        probe_url, opt_why = _content_probe_url(st, bool(cand.get("webJs")))
        if opt_why:
            raise RuntimeError("这一页的地址带了解不出的选项：%s" % opt_why)
        out, ok, why = await _probe_candidate(
            st, rows, probe_url, rule=str(cand.get("content") or ""))
        run_events.append_state(run_dir, 'candidate', 'tried', stage=stage, selector=str(cand.get("selector") or "")[:60], images=(cand.get("facts") or {}).get("images"), ok=bool(ok), why=str(why or "")[:80])
        if ok:
            mark_engine(rows)
            passed.append({"cand": cand, "rows": rows, "out": out})
    if len(passed) == 1:
        run_events.append_state(run_dir, 'candidate', 'accepted', stage=stage, shape=passed[0]["cand"]["shape"])
        return StageFill(passed[0]["out"], passed[0]["rows"], verified=True)
    if len(passed) > 1:
        pick = await pick_content([p["cand"] for p in passed])
        if pick is not None and 0 <= pick < len(passed):
            run_events.append_state(run_dir, 'candidate', 'accepted', stage=stage, index=pick + 1, options=len(passed))
            return StageFill(passed[pick]["out"], passed[pick]["rows"], verified=True)
        run_events.append_state(run_dir, 'candidate', 'fallback', stage=stage, reason="裁决不可用（超时/解析失败）", options=len(passed))
        return StageFill(passed[0]["out"], passed[0]["rows"], verified=True)
    if st.kind == "rendered_dom":
        runtime = st.runtime if isinstance(st.runtime, dict) else {}
        page_vars = runtime.get("page_vars") if isinstance(runtime.get("page_vars"), dict) else {}
        if not page_vars:
            return StageFill({}, [], "当前渲染页没有正文数据，不调用模型")
    return None



async def _derive_content_for_webjs(st: _Stage, rows: List[Dict[str, Any]]
                                      ) -> Tuple[List[Dict[str, Any]], bool]:
    """A′：`webJs` 只取数；跑一次 `@js:result` 看真实输出，按形状派生 `content`。

    这一步的内容只在页面运行时/加密里时，content 让模型写会去猜 `result` 的形状
    （实测把 URL 字符串当 `{html,images}` → 内容为空）。这里用引擎观察 webJs 的
    真实产出再派生：HTML/文本→`@js:result`；**裸地址行 → 判失败**（webJs 必须直接产最终 `<img>` 正文）。
    """
    from core.repair.content_shapes import derive_content_from_result

    webjs = next((r for r in rows
                  if r.get("field") == "webJs" and r.get("rule")), None)
    if not webjs:
        return rows, False
    probe_url, opt_why = _content_probe_url(st, True)
    if opt_why:
        _mark_content_failed([webjs], opt_why)
        run_events.append_state(st.run_dir, 'candidate', 'skipped', stage=st.stage, reason=opt_why[:120])
        return rows, False
    probe_rows = [{"field": "webJs", "rule": str(webjs["rule"])},
                  {"field": "content", "rule": "@js:result"}]
    out, ok, why = await _probe_candidate(st, probe_rows, probe_url, rule="@js:result")
    raw = str((step_of(out, st.stage, {}).get("structured") or {}).get("content") or "")
    if not raw.strip():
        run_events.append_state(st.run_dir, 'candidate', 'skipped', stage=st.stage, reason="webJs 的 @js:result 输出为空，无法派生 content")
        return rows, False
    if not ok:
        _mark_content_failed([webjs], why)
        run_events.append_state(st.run_dir, 'candidate', 'skipped', stage=st.stage,
                                reason="webJs 产出的结果不是可读正文：%s" % str(why or "")[:120])
        return rows, False
    rule = derive_content_from_result(raw)
    if not rule:
        run_events.append_state(st.run_dir, "candidate", "skipped", stage=st.stage,
                                reason="webJs 只返回裸地址行，不是最终正文；应直接产 <img> HTML")
        raise RuntimeError("webJs 只返回裸地址行，不是最终正文；请让 webJs 直接产 <img> HTML")
    content = next((r for r in rows if r.get("field") == "content"), None)
    if content is None:
        content = {"field": "content"}
        rows.append(content)
    content["rule"] = rule
    content["why"] = "webJs 产出经引擎观察后派生 content"
    content["pending_engine"] = True
    for k in ("ai_failed", "fail_code", "reason", "needs_material"):
        content.pop(k, None)
    run_events.append_state(st.run_dir, 'candidate', 'derived', stage=st.stage, content_rule=rule[:40], observed_len=len(raw))
    return rows, True



async def _fill_model(st: _Stage, *, on_event: Optional[Callable[..., None]] = None,
                      on_llm: Optional[Callable[[Dict[str, Any]], None]] = None,
                      wants: Optional[List[str]] = None,
                      fill_all: bool = False) -> StageFill:
    """模型补全：默认只补链路必需字段；``fill_all=True`` 时补本段全部可补字段。"""
    from core.agent_loop import run_loop
    from core.autofill import propose_fields

    stage, run_dir = st.stage, st.run_dir
    if wants is None:
        wants = propose_fields(stage, st.kind,
                               st.page_stats if isinstance(st.page_stats, dict) else None,
                               required_only=not fill_all,
                               material_verdict=st.facts.get("verdict") or "")
    # A′：内容在页面运行时（要 webJs）时，**不让模型写 content**——它看不到 webJs 的
    # 输出形状，只会猜（把 URL 串当 {html,images} → 空）。content 由下面按实际输出派生。
    if stage == "content" and "webJs" in (wants or []):
        wants = [f for f in wants if f != "content"]

    run_events.append_state(run_dir, 'ai_call', 'running', stage=stage, material_kind=st.kind, fields=list(wants or []))

    def _event(entity: str, to: str, /, **payload: Any) -> None:
        if on_event is not None:
            on_event(entity, to, **payload)
        else:
            run_events.append_state(run_dir, entity, to, **{"stage": stage, **payload})

    def _llm(record: Dict[str, Any]) -> None:
        """模型调用的账：**输入输出原文**（排查「它为什么这么说/为什么超时」只能看这个）。"""
        if on_llm is not None:
            on_llm(record)
        else:
            run_events.append_llm_call(run_dir,
                                       run_events.llm_record(record, step=stage))

    out = await run_loop(st.html, st.structured, st.source, st.base_url, stage, wants,
                         on_event=_event, on_llm=_llm, runtime=st.runtime,
                         material_kind=st.kind, page_stats=st.page_stats,
                         material_facts=st.facts, rejected=st.rejected,
                         keyword=str(st.url) if stage == "search" else "")
    rows = [r for r in (out.get("fields") or []) if r.get("rule")]
    if stage == "bookUrl":
        # tocUrl 是可选导航元数据：详情页本身有目录时留空。AI 常把第一条章节
        # 链接当目录页，快速验证只看到「取到一个 href」就判 ok；这里按 URL 形状
        # 拒绝，别把随后 toc 段直接带到章节正文页。
        book_url = str(st.base_url or st.url or "")
        for row in rows:
            if str(row.get("field") or "") != "toc_url":
                continue
            vals = [str(v) for v in (row.get("try_result") or {}).get("values") or []]
            if any(toc_url_looks_like_chapter(v, book_url) for v in vals):
                row["rule"] = ""
                row["reason"] = "目录页规则取到了章节链接，不能当 tocUrl；详情页已有目录时请留空"
                row["fail_code"] = "toc_url_is_chapter"
    if stage == "content":
        rows = [r for r in rows
                if not (r.get("field") == "content"
                        and content_placeholder_reason(st.html, r.get("rule")))]

    derived_ok = False
    if stage == "content" and any(r.get("field") == "webJs" and r.get("rule")
                                  for r in rows):
        rows, derived_ok = await _derive_content_for_webjs(st, rows)
    run_events.append_state(run_dir, 'ai_call', 'done', stage=stage, written=len(rows), budget=out.get("budget") or {})
    reason = str((out.get("budget") or {}).get("model_stop") or "")
    if not reason:
        seen: List[str] = []
        for row in (out.get("fields") or []):
            why = str(row.get("reason") or "").strip()
            if why and why not in seen:
                seen.append(why)
        reason = "；".join(seen)
    # webJs 是正文在页面运行时求值的唯一入口；Legado 只有 URL 规则带 webView 才执行它。
    # 这个事实由 StageFill 统一交给 job 处理，别在具体 job 再按字段判一次。
    needs_webview = stage == "content" and any(
        str(r.get("field") or "") == "webJs" and str(r.get("rule") or "").strip()
        for r in rows)
    return StageFill(st.result2, rows, reason, verified=bool(derived_ok),
                     needs_webview=needs_webview,
                     budget=(out.get("budget") or {}))




def _scope_fill(fill: StageFill, wants: Optional[List[str]]) -> StageFill:
    """把这一轮的产出行收进所选字段；``wants is None`` = 不限制。"""
    if wants is None:
        return fill
    allowed = set(wants)

    def keep(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [r for r in (rows or [])
                if str(r.get("field") or "") in allowed]

    return fill._replace(
        rows=keep(fill.rows),
        alternatives=tuple(keep(list(alt or [])) for alt in (fill.alternatives or ())))


async def plan_stage(st: StageMaterial, *,
                     on_event: Optional[Callable[..., None]] = None,
                     on_llm: Optional[Callable[[Dict[str, Any]], None]] = None,
                     wants: Optional[List[str]] = None,
                     fill_all: bool = False) -> StageFill:
    """**一段的填充判据（两条 job 共用）**：确定性候选 → 模型 → A′ → 材料事实。

    只读 ``st``，不改源；``on_event``/``on_llm`` 由 job 适配层提供（调试 job 用自己
    的事件账/llm 账；生成链不传，默认写本任务运行目录）。
    ``wants`` 给定时只产出这些字段（确定性候选与模型结果都按它过滤）；
    ``wants is None`` 时按 ``fill_all`` 决定模型补必需字段还是本段全部可补字段。
    """
    # 材料被站点拦住（验证页/挑战页，不是站点数据）：**不按这份材料写规则**。
    # 这条判据放这里，是因为它读的就是材料事实；放在各个 job 里会让同一条判据散成两份。
    if st.blocked:
        return StageFill(st.result, [], blocked=st.blocked)
    fill: Optional[StageFill] = None
    if st.stage in ("search", "toc") and not st.rejected:
        fill = await _fill_list(st)
    if fill is None and st.stage == "content":
        fill = await _fill_content(st)
    if fill is not None and wants is not None:
        fill = _scope_fill(fill, wants)
        if not fill.rows:
            fill = None
    if fill is None:
        fill = await _fill_model(st, on_event=on_event, on_llm=on_llm,
                                 wants=wants, fill_all=fill_all)
    if wants is not None:
        fill = _scope_fill(fill, wants)
    if st.rendered:
        fill = fill._replace(needs_webview=True)
    if not fill.rows and not fill.blocked:
        notes: List[str] = []
        if st.render_unsettled:
            from backend.jobs.debug_materials import unsettled_note

            notes.append(unsettled_note(st.render_settle_reason,
                                        st.render_settle_idle_ms))
        evidence = [str(e.get("note") or e.get("why") or "")
                    for e in (st.facts or {}).get("evidence") or []]
        evidence = [x for x in evidence if x]
        if evidence:
            notes.append("材料侧：" + "、".join(evidence))
        if notes:
            fill = fill._replace(reason=("%s；%s" % (fill.reason, "；".join(notes)))[:300])
    # URL 选项是源的请求策略：任何一条补全路径（候选/模型）都要把它继承回来。
    return _inherit_url_options(fill, st)
