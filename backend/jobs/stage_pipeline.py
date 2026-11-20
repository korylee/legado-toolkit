# -*- coding: utf-8 -*-
"""阶段材料与填充的共用层：两个 job（生成 / 调试 AI 补全）共用这一份判据。

- :class:`StageMaterial`：一段的上下文（源、地址、材料、事实、渲染状态）；
- :class:`StageFill`：一段的结论（规则、是否已验、原因、是否需要 webView）；
- :func:`read_material`：取材料 + 拦截判据 + 渲染升级（生成/调试同一套）；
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

    **用名字取，不靠位置数**：这一段有五个结论，位置元组让调用方只能靠顺序记忆；
    加一个结论就得改 8 处 return + 7 处解包（改错过一次）。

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
    #: 材料是**渲染升级**拿到的（kind 已是 rendered_dom）——下游的规则落源要挂 webView。
    rendered: bool = False
    #: 渲染完成了但侧车判**未稳定**（图片地址还在变）——用的是填充中的快照。
    render_unsettled: bool = False


_Stage = StageMaterial


async def read_material(source: Dict[str, Any], url: str, stage: str, timeout: int,
                        job_id: str, run_dir: pathlib.Path,
                        rejected: Optional[List[Dict[str, Any]]] = None,
                        *, result: Optional[Dict[str, Any]] = None,
                        cookie: str = "", proxy: str = "") -> StageMaterial:
    """取这一段的结果与材料，并判「这份材料是不是站点的正常数据」。

    拦截（`blocked` 非空）就直接交回：命中任一路判据都不让模型按这份材料写选择器
    ——写出来的只会指向拦截页自己的字段。

    ``result`` 已给（调试 job 已有现成结果）时不再重跑；否则自己调一次单步调试。
    渲染升级用的 cookie/proxy 也由调用方给（生成链按源、调试链按任务 payload）。
    """
    from backend.jobs.debug_materials import debug_step_material, step_health
    from core.page_layer import VERDICT_NEEDS_RENDER, material_facts

    inputs = dict(source=source, url=url, stage=stage, timeout=timeout,
                  job_id=job_id, run_dir=run_dir, rejected=rejected)

    def _stage(**kw: Any) -> StageMaterial:
        return StageMaterial(**inputs, **kw)

    if result is None:
        result = await _debug_once(source, url, stage, timeout, job_id, run_dir)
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
    upgraded = base._replace(facts=facts, page_stats=stats)
    # 判成「先渲染」→ 真渲染一次（生成链/调试链同一套）。
    # 搜索段的「url」是**关键词**不是页面地址，渲染不了，跳过（走原来的搜索）。
    if facts.get("verdict") == VERDICT_NEEDS_RENDER and stage != "search":
        from backend.jobs.debug_materials import engine_proxy, upgraded_material
        from core.debug_keys import render_key
        from core.urls import split_url_options

        pseudo = {"id": job_id,
                  "payload": json.dumps({"source": source}, ensure_ascii=False),
                  "result_json": json.dumps(result, ensure_ascii=False)}
        up = await asyncio.to_thread(
            upgraded_material, pseudo, job_id, stage,
            cookie=cookie, proxy=proxy or str(engine_proxy(source=source) or ""),
            run_dir=run_dir / "render")
        if up and not up.get("skipped"):
            rkind = str(up.get("kind") or "")
            rpage = up.get("page") or {}
            rfacts = material_facts(rpage.get("page_layer"), rkind)
            base_for_key = str(up.get("base_url") or "")
            if not base_for_key:
                raw = str(url)
                base_for_key = split_url_options(raw[2:] if raw.startswith("--") else raw)[0]
            try:
                rkey = render_key(stage, base_for_key)
            except ValueError:
                rkey = str(url)
            settled = up.get("settled")
            upgraded = upgraded._replace(
                url=rkey,
                html=str(up.get("html") or ""),
                base_url=str(up.get("base_url") or ""),
                kind=rkind,
                result=up.get("result") or result,
                structured=up.get("structured") or {},
                runtime=up.get("runtime") or {},
                facts=rfacts,
                page_stats=(rpage.get("page_layer") or {}).get("stats"),
                rendered=True,
                render_unsettled=(settled is False),
            )
            run_events.append_state(run_dir, "material", "rendered", stage=stage,
                                    cost_sec=up.get("cost_sec"), material_kind=rkind,
                                    settled=settled)
            if settled is False:
                run_events.append_state(
                    run_dir, "material", "unsettled", stage=stage,
                    reason="渲染完成但未稳定（图片地址仍在变），可能是填充中的快照",
                    settle_samples=up.get("settle_samples"))
        else:
            run_events.append_state(run_dir, "material", "skipped", stage=stage,
                                    reason=str((up or {}).get("skipped")
                                               or "渲染升级没有返回材料"))
    return upgraded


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
                      job_id: str, run_dir: pathlib.Path) -> Dict[str, Any]:
    """跑一次单步调试，返回它的结果体（`steps` / `pages` / `structured`）。

    直接调 `core.jvm_debug.run_jvm_debug`（它内部自己排队、自己等结果），不经过
    `jobs` 表：这个任务本身就是编排层，再为每一段建一个子任务会让观测流变成三层，
    而用户要看的是**这一次生成**的进度。
    """
    from core import jvm_debug

    run_events.append_state(run_dir, 'stage', 'debugging', stage=stage, url=url)
    t0 = time.monotonic()
    from backend.jobs.debug_materials import engine_proxy
    from core.proxy_policy import proxy_reachable, transport_failure
    from core.settings_store import resolve_proxy

    out = await asyncio.to_thread(
        jvm_debug.run_jvm_debug, copy.deepcopy(source), url,
        timeout=timeout, keep_run_dir=False, job_id=("%s-%s" % (job_id, stage)),
        proxy=engine_proxy(source=source))
    # 直连那次失败**可能**只是传输层问题：新源还没有健康（群组没判过），按判据只能直连，
    # 但它其实需要代理。结果说网络不通时拿代理再试一次——不靠预知，靠结果自纠；
    # 代理不可用就如实返回，不伪造通过。
    # **失败可能写在 step.detail 里**（引擎把单步失败记在步上，`out["error"]` 常是空），
    # 只查 `out["error"]` 会漏掉「直连超时」这种最常见的形态（实测 2026-11-08 包子）。
    step = step_of(out, stage, {})
    engine_error = str(out.get("error") or "") or str(step.get("detail") or "")
    if (transport_failure(engine_error) and not engine_proxy(source=source)):
        alt = resolve_proxy()
        if alt and proxy_reachable(alt):
            run_events.append_state(run_dir, 'stage', 'debug_retry', stage=stage, reason=str(out.get("error"))[:120], proxy=alt)
            out = await asyncio.to_thread(
                jvm_debug.run_jvm_debug, copy.deepcopy(source), url,
                timeout=timeout, keep_run_dir=False,
                job_id=("%s-%s-p" % (job_id, stage)), proxy=alt)
    run_events.append_state(run_dir, 'stage', 'debugged', stage=stage, cost_sec=round(time.monotonic() - t0, 1))
    return out if isinstance(out, dict) else {}



def _entry_facts(stage: str, out: Dict[str, Any], cand: Dict[str, Any],
                 keyword: str = "", book_url: str = "") -> Dict[str, Any]:
    """从**引擎实际取到的条目**里提裁决证据：条数、样例、关键词命中、同书占比。

    关键词命中/同书占比只是**证据**，不再是硬判据（模糊搜索、API 型章节地址都会
    让它们不成立）；硬约束由 `segment_usable` 判。
    """
    from core.quality import _book_token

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
    token = _book_token(book_url) if stage == "toc" else ""
    same = (sum(1 for u in urls if token and token in u) / len(urls)) if urls else 0.0
    list_key = "book_list" if stage == "search" else "chapter_list"
    return {"selector": str((cand.get("rules") or {}).get(list_key) or ""),
            "items": len(entries),
            "samples": [{"name": n[:24], "url": u[:60]}
                        for n, u in zip(names, urls)][:3],
            "keyword_hits": round(hits, 2), "same_book": round(same, 2)}



def _strong_list_evidence(stage: str, facts: Dict[str, Any]) -> bool:
    """引擎取到的事实是否已经**足以拍板**（够强就不用第二候选、不用裁决）。

    这是可核事实，不是语义猜测：toc 的章节几乎全含书页 id；search 的条目几乎全含
    搜索词。实测 2026-11-08 包子/benzhu：toc 命中率 100%，省掉一次引擎调用与一次裁决。
    """
    items = int(facts.get("items") or 0)
    if stage == "toc":
        return items >= 3 and float(facts.get("same_book") or 0) >= 0.8
    return items >= 2 and float(facts.get("keyword_hits") or 0) >= 0.5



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



def _weak_list_evidence(stage: str, facts: Dict[str, Any]) -> bool:
    """单候选时，引擎事实是否**弱到不足以落源**。

    - toc：一半以上章节链接不含书页 id/slug → 多半选中了推荐/日更列表；
    - search：一半以上书名不含搜索词 → 多半选中了导航/页脚。

    多候选由裁决看证据；这里管「只有一条、且证据弱」——语义闸移出
    `segment_usable` 之后，这类单候选原本会直接落源（实测 2026-11-08 benzhu 页脚链接）。
    """
    items = int(facts.get("items") or 0)
    if stage == "toc":
        return items >= 2 and float(facts.get("same_book") or 0) < 0.5
    return items >= 1 and float(facts.get("keyword_hits") or 0) < 0.5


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



async def _fill_list(st: _Stage) -> Optional[StageFill]:
    """列表段（search/toc）：确定性候选**逐条交引擎验硬约束**（语义只作证据）；
    多条通过时由 agent 在验过的候选里选，选不出来按旧谓词偏好回退并标注。

    ``None`` = 没有可落源的候选，调用方继续走模型补全。
    """
    from core.repair.arbiter import pick_entries
    from core.repair.list_candidates import list_candidates

    stage, run_dir = st.stage, st.run_dir
    kw = str(st.url) if stage == "search" else ""
    passed: List[Dict[str, Any]] = []
    # 预算：最多验 2 条（每条一次引擎）。候选已按条目数/前缀排序；
    # 第一条证据够强就早退——不用第二候选，也不用裁决。
    for cand in list_candidates(stage, st.html, keyword=kw)[:2]:
        rows = [{"field": k, "rule": v, "why": cand["why"]}
                for k, v in cand["rules"].items()]
        probe_out, ok, _why = await _probe_candidate(st, rows, st.url)
        facts = _entry_facts(stage, probe_out, cand, keyword=kw,
                             book_url=str(st.url) if stage == "toc" else "")
        run_events.append_state(run_dir, 'candidate', 'tried', stage=stage, selector=facts["selector"][:60], items=facts["items"], ok=bool(ok), keyword_hits=facts["keyword_hits"], same_book=facts["same_book"])
        if not ok:
            continue
        passed.append({"cand": cand, "rows": rows, "out": probe_out,
                       "facts": facts})
        if _strong_list_evidence(stage, facts):
            run_events.append_state(run_dir, 'candidate', 'strong', stage=stage, items=facts["items"])
            return StageFill(passed[-1]["out"], passed[-1]["rows"], verified=True)
    if len(passed) == 1:
        facts = passed[0]["facts"]
        if _weak_list_evidence(stage, facts):
            # 单候选但证据弱：**不落源**，把这一事实交出去，让模型带着关键词再试
            # （提示词已带「本次搜索关键词」）；模型也不给就如实停（原因码在事件里）。
            run_events.append_state(run_dir, 'candidate', 'weak', stage=stage, items=facts["items"], keyword_hits=facts["keyword_hits"], same_book=facts["same_book"])
        else:
            run_events.append_state(run_dir, 'candidate', 'accepted', stage=stage, index=1, options=1)
            return StageFill(passed[0]["out"], passed[0]["rows"], verified=True)
    if len(passed) > 1:
        pick = await pick_entries(stage, [p["facts"] for p in passed],
                                  {"keyword": kw})
        if pick is not None and 0 <= pick < len(passed):
            run_events.append_state(run_dir, 'candidate', 'accepted', stage=stage, index=pick + 1, options=len(passed))
            return StageFill(passed[pick]["out"], passed[pick]["rows"], verified=True)
        # 裁决不可用时的回退偏好：旧谓词降级成「排序依据」，不再当硬判据
        evidence_key = "keyword_hits" if stage == "search" else "same_book"
        pick = max(range(len(passed)),
                   key=lambda i: passed[i]["facts"].get(evidence_key) or 0)
        run_events.append_state(run_dir, 'candidate', 'fallback', stage=stage, reason="裁决不可用（超时/解析失败）", index=pick + 1, options=len(passed))
        return StageFill(passed[pick]["out"], passed[pick]["rows"], verified=True)
    return None



async def _fill_content(st: _Stage) -> Optional[StageFill]:
    """正文候选：静态形态优先、接口发现次之。**候选逐条交引擎验**，单条通过零模型；
    多条通过时由 agent 在**验过的候选**里选，选不出来按结构排序回退并标注。

    ``None`` = 没有可落源的候选，调用方继续走模型补全。
    """
    from core.fetch import fetch as _fetch
    from core.proxy_policy import proxy_for_source
    from core.repair.arbiter import pick_content
    from core.repair.content_shapes import candidates as content_candidates
    from core.debug_keys import build_key

    stage, run_dir = st.stage, st.run_dir
    raw_url = str(st.url)[2:] if str(st.url).startswith("--") else str(st.url)
    proxy = proxy_for_source(source=st.source)

    def _fetch_js(u, _proxy=proxy):
        return _fetch(u, timeout=15, proxy=_proxy)

    tried = {str(e.get("rule") or "") for e in (st.rejected or [])}
    passed: List[Dict[str, Any]] = []
    cand_list = content_candidates(st.html, raw_url, fetch_js=_fetch_js)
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
        probe_url = str(st.url)
        # content 段必须从章节点起跑（App 靠 key 的 `--` 前缀分派）；只给详情/章节
        # 裸地址会被当书 URL，content 规则根本不会执行，webJs 也就无从派生正文。
        probe_url = build_key("content", probe_url)
        if cand.get("webJs"):
            from core.urls import ensure_option

            after, _state, why = ensure_option(probe_url, "webView", True)
            if why:
                raise RuntimeError("这一页的地址带了解不出的选项：%s" % why)
            probe_url = after
        out, ok, why = await _probe_candidate(
            st, rows, probe_url, rule=str(cand.get("content") or ""))
        run_events.append_state(run_dir, 'candidate', 'tried', stage=stage, selector=str(cand.get("selector") or "")[:60], images=(cand.get("facts") or {}).get("images"), ok=bool(ok), why=str(why or "")[:80])
        if ok:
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
    return None



async def _derive_content_for_webjs(st: _Stage, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A′：`webJs` 只取数；跑一次 `@js:result` 看真实输出，按形状派生 `content`。

    这一步的内容只在页面运行时/加密里时，content 让模型写会去猜 `result` 的形状
    （实测把 URL 字符串当 `{html,images}` → 内容为空）。这里用引擎观察 webJs 的
    真实产出再派生：HTML/文本→`@js:result`；**裸地址行 → 判失败**（webJs 必须直接产最终 `<img>` 正文）。
    """
    from core.debug_keys import render_key
    from core.repair.content_shapes import derive_content_from_result

    webjs = next((r for r in rows
                  if r.get("field") == "webJs" and r.get("rule")), None)
    if not webjs:
        return rows
    from core.debug_keys import build_key

    probe_url = str(st.url)
    if not st.rendered:
        try:
            probe_url = render_key(st.stage, str(st.base_url or ""))
        except ValueError:
            probe_url = str(st.url)
    # A′ 自己的探针也要用「正文步」key：裸地址会被 App 当书 URL，
    # @js:result 不会执行，结果永远是空（实测 koudai 正文补全）。
    probe_url = build_key(st.stage, probe_url)
    probe_rows = [{"field": "webJs", "rule": str(webjs["rule"])},
                  {"field": "content", "rule": "@js:result"}]
    out, _ok, _why = await _probe_candidate(st, probe_rows, probe_url, rule="@js:result")
    raw = str((step_of(out, st.stage, {}).get("structured") or {}).get("content") or "")
    if not raw.strip():
        run_events.append_state(st.run_dir, 'candidate', 'skipped', stage=st.stage, reason="webJs 的 @js:result 输出为空，无法派生 content")
        return rows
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
    return rows



async def _fill_model(st: _Stage, *, on_event: Optional[Callable[..., None]] = None,
                      on_llm: Optional[Callable[[Dict[str, Any]], None]] = None,
                      wants: Optional[List[str]] = None) -> StageFill:
    """模型补全：**只补链路必需的那几格**（一次问全段会把模型问垮，实测 2026-10-27）。"""
    from core.agent_loop import run_loop
    from core.autofill import propose_fields

    stage, run_dir = st.stage, st.run_dir
    if wants is None:
        wants = propose_fields(stage, st.kind,
                               st.page_stats if isinstance(st.page_stats, dict) else None,
                               required_only=True,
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

    if stage == "content" and any(r.get("field") == "webJs" and r.get("rule")
                                  for r in rows):
        rows = await _derive_content_for_webjs(st, rows)
    run_events.append_state(run_dir, 'ai_call', 'done', stage=stage, written=len(rows), budget=out.get("budget") or {})
    reason = str((out.get("budget") or {}).get("model_stop") or "")
    if not reason:
        reason = "；".join(str(r.get("reason") or "") for r in (out.get("fields") or [])
                          if r.get("reason"))
    # webJs 是正文在页面运行时求值的唯一入口；Legado 只有 URL 规则带 webView 才执行它。
    # 这个事实由 StageFill 统一交给 job 处理，别在 agent_loop_job 再按字段判一次。
    needs_webview = stage == "content" and any(
        str(r.get("field") or "") == "webJs" and str(r.get("rule") or "").strip()
        for r in rows)
    return StageFill(st.result2, rows, reason, needs_webview=needs_webview)




async def plan_stage(st: StageMaterial, *,
                     on_event: Optional[Callable[..., None]] = None,
                     on_llm: Optional[Callable[[Dict[str, Any]], None]] = None,
                     wants: Optional[List[str]] = None) -> StageFill:
    """**一段的填充判据（两条 job 共用）**：确定性候选 → 模型 → A′ → 材料事实。

    只读 ``st``，不改源；``on_event``/``on_llm`` 由 job 适配层提供（调试 job 用自己
    的事件账/llm 账；生成链不传，默认写本任务运行目录）。
    """
    fill: Optional[StageFill] = None
    if st.stage in ("search", "toc") and not st.rejected:
        fill = await _fill_list(st)
    if fill is None and st.stage == "content":
        fill = await _fill_content(st)
    if fill is None:
        fill = await _fill_model(st, on_event=on_event, on_llm=on_llm, wants=wants)
    if st.rendered:
        fill = fill._replace(needs_webview=True)
    if not fill.rows and not fill.blocked:
        notes: List[str] = []
        if st.render_unsettled:
            notes.append("渲染未稳定（图片地址还在变），可能是填充中的快照")
        evidence = [str(e.get("note") or e.get("why") or "")
                    for e in (st.facts or {}).get("evidence") or []]
        evidence = [x for x in evidence if x]
        if evidence:
            notes.append("材料侧：" + "、".join(evidence))
        if notes:
            fill = fill._replace(reason=("%s；%s" % (fill.reason, "；".join(notes)))[:300])
    return fill
