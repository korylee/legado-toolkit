# -*- coding: utf-8 -*-
"""规则试跑接口：按完整链路回放 source。"""

import asyncio
import json
import urllib.parse

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException

from backend.deps import get_store
from backend.jobs import debug_materials, runner
from backend.schemas import (
    AgentPlanRequest,
    RepairRequest,
    AppDebugRequest,
    AutofillRunRequest,
    AppHostRequest,
    CandidatesRequest,
    CandidateVerifyRequest,
    GenerateSourceRequest,
    ImageProbeRequest,
    JvmDebugRequest,
    OutlineRequest,
    RuleTryRequest,
)

router = APIRouter()


def _debug_timeout_or_400(timeout: Optional[int], stage: str = "") -> int:
    """这次调试的墙钟预算：**不传就按段取**（`debug.stage_timeout[stage]`），
    跑整链（没有具体步骤）才吃 `debug.chain_timeout`。默认值只在 settings_store
    一处（AGENTS #8；写死 60 曾与桥的渲染上限同值、互相掐死）。显式传值越界
    直接 400、不静默夹——夹了用户就不知道自己设的数没生效。"""
    from core import settings_store

    if timeout is None:
        timeout = (settings_store.debug_stage_timeout(stage) if stage
                   else settings_store.debug_chain_timeout())
    lo, hi = settings_store.LIMITS["debug_stage_timeout"]
    if not lo <= int(timeout) <= hi:
        raise HTTPException(400, "调试预算须在 %d～%d 秒（收到 %s）" % (lo, hi, timeout))
    return int(timeout)


def _require_source_url(source: Dict[str, Any]) -> str:
    """bookSourceUrl 非空检查；返回 strip 过的**原文**（App 侧拿它精确匹配 tag）。"""
    tag = str((source or {}).get("bookSourceUrl", "") or "").strip()
    if not tag:
        raise HTTPException(400, "缺少 bookSourceUrl")
    return tag


@router.post("/image-probe")
async def image_probe_endpoint(body: ImageProbeRequest):
    """图片地址探测（按需/调试后）：同一份 core.image_probe，带源代理与 header 合并。"""
    from core.content_images import content_image_urls
    from core.image_probe import probe_source_images

    urls = content_image_urls(body.content)
    probe = probe_source_images(body.source, urls, body.page_url, force=bool(body.force))
    fact = probe.fact
    return {"verdict": fact.verdict, "note": fact.note,
            "required_header": dict(fact.required_header),
            "merged_header": probe.merged_header, "header_error": probe.header_error,
            "evidence": fact.evidence[:12]}


@router.post("/apply-header")
async def apply_header_endpoint(body: ImageProbeRequest):
    """把探测给出的请求头落进源（**唯一实现**在 `core.header_apply`）。

    复核判据是**这件事自己的目标**：落完之后这些图片地址必须真的能加载；加载不了就回滚，
    不让「加了个头」变成新的坏源。
    """
    from core.content_images import content_image_urls
    from core.header_apply import apply_required_header
    from core.image_probe import probe_source_images

    source = body.source if isinstance(body.source, dict) else {}
    urls = content_image_urls(body.content)
    required = dict(body.required_header or {})
    if not urls:
        raise HTTPException(400, "缺少图片地址：先调试正文，再补请求头")

    def verify(patched):
        again = probe_source_images(patched, urls, body.page_url, force=True)
        ok = str(again.fact.verdict) == "usable"
        return ok, "" if ok else str(again.fact.note or "图片仍然打不开")

    outcome = await asyncio.to_thread(apply_required_header, source, required,
                                      verify=verify)
    return {"status": outcome.status, "scope": outcome.scope,
            "written": outcome.written, "changed": outcome.changed,
            "source": outcome.source, "merged_header": outcome.merged_header,
            "reason": outcome.reason}


@router.get("/meta")
async def rules_meta():
    """规则域的**结构事实**下发：规则组 → 该组规则求值所在的步骤。

    前端的新鲜度判定（生成后验证「改了哪组规则就过期哪些步骤」）原来自己抄
    一份这个映射——后端改了求值位置它会静默判错，这里从 ``core.verify`` 读
    唯一一份。
    """
    from core.verify import RULE_GROUP_TO_STEPS

    return {"rule_group_to_steps": RULE_GROUP_TO_STEPS}


def _debug_key(body, source: Dict[str, Any], keyword: str) -> str:
    """请求 → App 的调试 key。``key`` 非空时原样用（手工覆盖口）；否则由
    ``target`` + ``query`` 语义化拼装——App 的 key 语法只在 `core.debug_keys`
    一份，前端不再各抄一遍。发现页回落用的 ``exploreUrl`` 从 source 原文取
    （与调试 tag 同一原则：不做任何规范化）；非字符串（数组形态）视为没配。

    ``render=True`` 时走**强制渲染形态**（`:func:`core.debug_keys.render_key``）：
    它仍是本机引擎（jvm 通道）的调试，只是 key 上多了 ``,{"webView":true}``——
    不另造通道（本机渲染就是 jvm 渲染）。``query`` 必须是那一步的 URL 原文。
    """
    from core.debug_keys import build_key, render_key, step_for_target

    explicit = str(body.key or "").strip()
    if bool(getattr(body, "render", False)):
        if explicit:
            raise HTTPException(400, "render 与 key 只能选一个：render 由 URL 拼渲染 key")
        try:
            return render_key(step_for_target(str(body.target or "")),
                              str(body.query or ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
    if explicit:
        return explicit
    raw_explore = source.get("exploreUrl")
    explore_url = str(raw_explore or "").strip() if isinstance(raw_explore, str) else ""
    try:
        return build_key(body.target, body.query, explore_url=explore_url, keyword=keyword)
    except ValueError as e:
        # 拼装口径的错（目标不合法 / 发现页没得回落）在这里转 400：
        # 原因要一路走到界面，不能静默换成一个别的目标（AGENTS #4）
        raise HTTPException(400, str(e))


@router.post("/jvm-debug", status_code=202)
async def jvm_debug(body: JvmDebugRequest, st=Depends(get_store)):
    """提交一次本机引擎调试（S5-A4）：**不填 IP、不推送**，立刻返回任务号。

    调试已经是一个**异步任务**（``kind="jvm_debug"``，执行体见
    ``backend/jobs/jvm_debug_job``）：过程走那一条观测流
    （``GET /api/jobs/{id}/stream``），跑完的返回体在 ``GET /api/jobs/{id}/detail``。
    界面因此不必再"空等待"——等待期就能看到正在跑哪一步、谁占着引擎。

    入参校验、环境就绪快照、key 拼装仍然在**提交之前**做完：不合法要当场 400 说清，
    不能变成一个"跑起来才知道不对"的任务（AGENTS #4）。
    """
    from backend.jobs.jvm_debug_job import debug_payload
    from core import settings_store
    from core.jvm_env import readiness

    if int(body.timeout or 0) <= 0 and body.timeout is not None:
        raise HTTPException(400, "timeout 必须是正数")
    timeout = _debug_timeout_or_400(body.timeout, str(body.target or ""))
    # 代理：**按源判据**（`core.proxy_policy`），不是「配了就一律用」。
    # 无条件套全局代理踩过两次（都是生成链）：直连可达的源经代理反而取不到；
    # 代理是死端口时（2026-11-05 实测 127.0.0.1:7890 CLOSED）**所有**引擎请求
    # 都 `ConnectException`，整条链一次都跑不起来——而来源只是用户在设置里留着
    # 一个代理。调试这条路现在与生成链同一份判据：需翻墙 **且** 端口可连才走。
    from core.proxy_policy import proxy_for_source
    from core.loader import _normalize_url

    source = dict(body.source or {})
    latest = st.checks_map().get(_normalize_url(str(source.get("bookSourceUrl") or ""))) or {}
    if latest.get("proxy_required") is not None:
        source["proxy_required"] = latest.get("proxy_required")

    jvm_conf = settings_store.load().get("jvm", {})
    readiness_result = readiness(
        jvm_conf.get("app_repo", ""), jvm_conf.get("android_sdk_dir", ""))
    # key 在占 lane **之前**拼好：入参不合法就快速 400，不占着 JVM lane 报错
    keyword = str(jvm_conf.get("keyword") or settings_store.DEFAULTS["jvm"]["keyword"])
    key = _debug_key(body, source, keyword)
    payload = debug_payload(source, key=key, timeout=timeout,
                            cookie=body.cookie or "",
                            proxy=proxy_for_source(source),
                            readiness=readiness_result,
                            target=body.target, query=body.query,
                            key_override=bool(str(body.key or "").strip()))
    # JVM 与批量校验共用一条 lane：批量占用时调试排在下一块之前；已有调试/刷新冲突才返回 409。
    try:
        job_id = runner.submit("jvm_debug", payload, lane="jvm", lane_kind="debug")
    except runner.JvmLaneBusyError as exc:
        raise HTTPException(409, str(exc))
    return {"job_id": job_id, "kind": "jvm_debug",
            "events": "/api/jobs/%s/stream" % job_id}


@router.post("/app-debug")
async def app_debug(body: AppDebugRequest):
    """连 App 跑一次调试：借阅读 App 的调试 WebSocket 走完整链路（含 JS 规则）。

    返回体与**本机引擎调试**（``/rules/jvm-debug``）**同形状**（steps / pages），
    前端抽屉与卡片零改动——两条通道的区别只有「在哪台引擎上跑」。

    `tag` **必须用 ``bookSourceUrl`` 的导入原文**：App 的
    ``getBookSource(tag)?.let{}`` 查不到源就什么都不做——表现为静默无响应，
    排查成本极高。详情接口返回的对象里这个字段就是原文，所以这里不做任何
    规范化（尤其不要 ``rstrip("/")`` / ``lower()``）。
    """
    from core.app_debug import run_app_debug
    from core import settings_store

    source = dict(body.source or {})
    tag = _require_source_url(source)
    host = str(body.host or "").strip()
    if not host:
        raise HTTPException(400, "缺少 App 的 IP（App 通知栏里有）")
    # key 在推送**之前**拼好：入参不合法就快速 400——不能先把源推进 App
    # 才发现 key 拼不出来（推送会改 App 里的数据，失败要留给真正的失败）
    jvm_conf = settings_store.load().get("jvm", {})
    keyword = str(jvm_conf.get("keyword") or settings_store.DEFAULTS["jvm"]["keyword"])
    key = _debug_key(body, source, keyword)
    if body.push:
        # 调试 WS 的 tag 是拿去 App 库里精确匹配的，库里没有这个源就静默无响应。
        # 先推一次（App 侧是 REPLACE，幂等），新源/改过还没保存的源就都能调试了。
        from core.app_debug import push_source

        ok, err = await asyncio.to_thread(push_source, host, source, body.port or None)
        if not ok:
            return {"error": "推送到 App 失败：%s" % (err or "未知原因")}
    try:
        # run_app_debug 是同步阻塞的（标准库 socket 收发），必须让出事件循环。
        # 连不上/超时它自己会返回带 error 的结果体（不抛），
        # 这里兜的是脏端口之类的入参异常——同样给 400，不给 500。
        # 预算与本机引擎同源（settings_store.debug_chain_timeout）：两条通道的
        # 「等多久」不一样而没人知道，是查不出来的不一致（AGENTS #8）
        return await asyncio.to_thread(
            run_app_debug, host, tag, key,
            body.port or None, settings_store.debug_chain_timeout(), source,
        )
    except Exception as e:
        raise HTTPException(400, "连 App 调试失败: %s: %s" % (type(e).__name__, e))


@router.post("/app-preflight")
async def app_preflight(body: AppHostRequest):
    """连 App 调试前的预检。

    把以前那个「点完等 60 秒、什么都不发生」拆成能对症的状态：
    连不上 / App 里没有这个源 / App 里是旧版本 / 可以直接调试。

    传**完整 source**（不是只传 URL）：要拿它和 App 里那份比对规则，
    才能发现「App 里有，但是旧版本」——那种情况下直接调试跑的是旧规则，
    结果看着正常、答的却不是你在改的东西。
    """
    from core.app_debug import preflight

    source = dict(body.source or {})
    _require_source_url(source)
    return await asyncio.to_thread(
        preflight, str(body.host or "").strip(), source, body.port or None)


@router.post("/app-push")
async def app_push(body: AppHostRequest):
    """把源推送到 App（幂等）。

    **会改动用户 App 里的书源数据**——新增或覆盖同 URL 的源。所以只由用户
    显式点击触发，任何流程都不得自动调用。失败不抛 400，把原因放在 body 里，
    前端好就地提示。
    """
    from core.app_debug import push_source

    source = dict(body.source or {})
    host = str(body.host or "").strip()
    if not host:
        return {"ok": False, "error": "没有填 App 的 IP"}
    ok, err = await asyncio.to_thread(push_source, host, source, body.port or None)
    return {"ok": ok, "error": err}


@router.post("/verify-candidate")
async def verify_candidate_rule(body: CandidateVerifyRequest):
    """用本机真实 JVM 引擎验收一条候选规则。

    这是用户显式点击后的动作：只运行临时源副本，不保存源、不推送 App。候选的最终
    结论由目标步骤给出，不能用整条链的 ``all_ok`` 替代；引擎不可用时返回结构化
    状态，让前端显示原因而不是把它当成规则失败。
    """
    from core import settings_store
    from core.jvm_debug import run_jvm_debug
    from core.jvm_env import readiness
    from core.repair.suggest import verify_candidate

    timeout = _debug_timeout_or_400(body.timeout, str(body.target or ""))

    source = dict(body.source or {})
    _require_source_url(source)

    jvm_conf = settings_store.load().get("jvm", {})
    readiness_result = readiness(
        jvm_conf.get("app_repo", ""), jvm_conf.get("android_sdk_dir", ""))
    from core.proxy_policy import proxy_for_source

    proxy = proxy_for_source(source)

    def run_candidate(src, key, run_timeout):
        return run_jvm_debug(src, key=key, timeout=run_timeout,
                              cookie=body.cookie or "", proxy=proxy,
                              readiness_result=readiness_result)

    try:
        return await runner.run_in_lane(
            "jvm", "debug", verify_candidate, source, body.field, body.rule,
            body.target, body.query, timeout, run_candidate)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(400, "候选引擎验收失败：%s：%s" %
                            (type(exc).__name__, exc))




@router.post("/candidates")
async def rule_candidates(body: CandidatesRequest):
    """从已抓到的 HTML 里猜「这一步该写什么规则」，**不发网络请求、不调模型**。

    启发式的唯一一份在 ``core/candidates``（前端 ruleCandidates.js 已随本次
    下沉删除）。返回体里每条候选都带 count / samples / hits / uniq / ratio；
    空列表是个结论（页面上确实没有），前端连同诊断一起展示。
    """
    from core.candidates import find_candidates

    if not (body.html or "").strip():
        raise HTTPException(400, "这一步没有页面 HTML，先抓到页面再找候选")
    try:
        candidates = await asyncio.to_thread(find_candidates, body.html, body.kind, body.limit)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, "候选生成失败：%s：%s" % (type(e).__name__, e))
    return {"candidates": candidates}


@router.post("/agent-plan")
async def agent_plan(body: AgentPlanRequest):
    """首屏五格决策：现状 / 解决 / 取证 / AI 补足。

    判据一份在 `core/agent_plan`（缺口唯一、fix 与 probe 分栏、AI 只认合格材料）；
    这里只把前端**观测到的事实**转成上下文——不发请求、不落库、不调用模型。
    """
    from core.agent_context import build_agent_context
    from core.agent_plan import build_plan

    context = build_agent_context(body.model_dump())
    return build_plan(context, model_available=body.model_available)


@router.post("/repair", status_code=202)
async def repair(body: RepairRequest):
    """提交一次修复任务（kind="repair"）：过程与结论走任务事件流，工作台按补丁落草稿。"""
    if not (body.source and body.stage and body.debug_job_id):
        raise HTTPException(400, "缺 source / stage / debug_job_id")
    return {"job_id": runner.submit("repair", {
        "source": body.source, "stage": body.stage,
        "debug_job_id": body.debug_job_id, "keyword": body.keyword,
        "timeout": body.timeout, "cookie": body.cookie, "proxy": body.proxy})}


@router.post("/outline")
async def rule_outline(body: OutlineRequest, st=Depends(get_store)):
    """这一步页面的 **DOM 大纲**（缩进树）：人写选择器要看的是标签 / class / 层级，
    不是 30 万字符的原文。

    判据一份在 `core.repair.evidence.dom_outline`（AI 提示词用的同一份实现），
    这里只是把它端到人眼前，**不新增第二套解析**。行数是显示的预算（比提示词宽），
    超了**自报不全**（AGENTS #4：不能把「前 N 行」说成全部）。
    """
    from core.material import can_fill_dom
    from core.repair.evidence import DISPLAY_OUTLINE_LINES, dom_outline

    job = st.get_job(body.job_id)
    # 材料的取法与自报原因（没有任务 / 没有这一步 / 没有页面）都在共用件里；
    # 种类决定「这份东西能不能当 DOM 看」——`webjs_output` 是一串脚本返回值，
    # 压大纲会得到空树，而看起来像「这页没有结构」（AGENTS #12：读不到 ≠ 没有）
    html, _base_url, _result, kind, _structured, _runtime = (
        debug_materials.debug_step_material(job, body.job_id, body.step))
    if not can_fill_dom(kind):
        raise HTTPException(
            400, "这一步的材料是页面脚本的输出，不是 DOM——先去掉脚本再单步调试"
                 "（webJs 规则或 URL 里的 js 选项；去掉后渲染出的页面会作为材料回来）")
    # 多取一行用来判截断：够了就说明后面还有（与 dom_outline 的预算语义共用一份实现）
    text = await asyncio.to_thread(dom_outline, html, DISPLAY_OUTLINE_LINES + 1)
    lines = text.split("\n")
    truncated = len(lines) > DISPLAY_OUTLINE_LINES
    return {
        "text": "\n".join(lines[:DISPLAY_OUTLINE_LINES]) if truncated else text,
        "truncated": truncated,
        "max_lines": DISPLAY_OUTLINE_LINES,
    }


#: 找「最近一次调试」时最多看几条任务行。调试链路已经按源地址抽好（`source_url_raw`），
#: 所以这是在**轻量行**上筛，不解析 `result_json`——只有命中的那一条才去取全量。
_LAST_DEBUG_SCAN = 50
#: 返回的页面元数据条数上限（一份调试结果按 `page_id` 去重后天然 ≤ MAX_PAGES）
_LAST_DEBUG_PAGES = 8


@router.get("/last-debug")
def last_debug(source_url: str = "", st=Depends(get_store)):
    """某个源**最近一次成功的调试**：页面材料与各步的地址。

    编辑页要用它做三件事：快验（`rule-try` 要 `job_id`）、AI 补全、以及从**正文页**
    而不是搜索页起跑。这三件在编辑页都没有来源——材料挂在调试任务行上，而编辑页
    从来没有任务号。这个端点就是把那个缺口补上：**不给它，编辑页只能再跑一次全链**。

    只回**元数据**：`pages[].html` 一份就可能上百 KB，且前端要的是「有哪些页面、
    什么地址、什么时候抓的」。要页面正文有别的端点（材料栏自己取）。
    """
    from core.loader import _normalize_url

    want = _normalize_url(source_url)
    if not want:
        raise HTTPException(400, "缺少 source_url")
    for row in st.list_jobs(kind="jvm_debug", statuses=("done",), limit=_LAST_DEBUG_SCAN):
        if _normalize_url(str(row.get("source_url_raw") or "")) != want:
            continue
        job = st.get_job(str(row.get("id") or ""))
        if not job:
            continue
        try:
            result = json.loads(job.get("result_json") or "{}")
        except ValueError:
            continue
        if not isinstance(result, dict):
            continue
        pages = [
            {"page_id": str(p.get("id") or ""), "url": str(p.get("url") or ""),
             "fetched_at": str(p.get("fetched_at") or ""),
             "origin": str(p.get("origin") or ""),
             "material_kind": str(p.get("material_kind") or ""),
             "len": p.get("len")}
            for p in (result.get("pages") or [])[:_LAST_DEBUG_PAGES]
            if isinstance(p, dict)
        ]
        steps = [
            {"name": str(s.get("name") or ""), "page_id": str(s.get("page_id") or ""),
             "url": str(s.get("url") or ""), "verdict": str(s.get("verdict") or "")}
            for s in (result.get("steps") or [])
            if isinstance(s, dict)
        ]
        # done 不等于拿到了材料：失败/握手错误的调试任务同样 done，pages 会是空。
        # 拿它当「最近一次」会把更早一次真材料遮住，编辑页据此又说「先跑一次」（AGENTS #4）。
        if not pages:
            continue
        return {"job_id": str(row.get("id") or ""),
                "at": str(row.get("updated_at") or row.get("created_at") or ""),
                "pages": pages, "steps": steps}
    # 没找到不是错：编辑页据此提示「先跑一次调试」，不该弹一个红色错误
    return {"job_id": "", "at": "", "pages": [], "steps": []}


@router.post("/rule-try")
async def rule_try(body: RuleTryRequest, st=Depends(get_store)):
    """轻量验证：拿这一步的整页 HTML 直跑一条规则（不跑调试链），秒级返回。

    编排判据一份在 `core.rule_try`（daemon 优先、Gradle 回落，形状闸门在后端）；
    它只回答「这条规则选不选得中」，**不替代整步验收**（AGENTS #3）——
    写入草稿后仍要点「单步调试验证」。
    """
    job = st.get_job(body.job_id)
    source = debug_materials.job_source(job)
    html, base_url, _r, kind, _structured, runtime = (
        debug_materials.debug_step_material(job, body.job_id, body.step))
    if not (body.rule or "").strip():
        raise HTTPException(400, "规则为空：先填一条再试")
    # 闸与执行都收在 `core.rule_try`（一份判据，两个调用方：这里与 `agent_loop._try`）：
    # `refusal_code` 不跑引擎、便宜；`fast_verify` 才真跑。页面脚本那一路吃 `runtime`
    # 里的 `page_vars`（侧车采的形状），没有它就给「答不了」而不是跑出一句假的取不到。
    from core.rule_try import (fast_verify, refusal_code, refusal_result,
                              unfaithful_after_run)

    why = refusal_code(body.step, body.field or "", kind, body.rule, runtime, source)
    if why:
        return refusal_result(why)
    out = await asyncio.to_thread(
        fast_verify, source, body.step, body.field or "", html, base_url,
        body.rule, kind, runtime)
    # **跑完仍取到空**时再判一次：层是 L3/L4 说明目标只在运行时/接口里，
    # 这份静态材料读不到它——那时的「取到空」不是「规则没选中」（判据在 core.rule_try）。
    # 放在这里是因为它要读 `pages[].page_layer`，那是任务行上的事实，不是引擎的返回值。
    from core.page_layer import material_verdict

    layer = debug_materials.debug_step_layer(job, body.job_id, body.step)
    after = unfaithful_after_run(out, material_verdict(layer, kind))
    return refusal_result(after) if after else out


@router.post("/agent-loop")
async def agent_loop(body: AutofillRunRequest, st=Depends(get_store)):
    """免费段同步返回，AI 段**提交成任务**（``kind="agent_loop"``，返回 ``job_id``）。

    免费段（:func:`core.autofill.autofill_detail`）不发模型请求、不动引擎，秒级返回；
    AI 段（:func:`core.agent_loop.run_loop`）花模型调用，**只能由用户显式点**
    （同 `/app-push` 那条花钱的边界）。两条路都从任务行取材料，前端只报引用。

    验收仍是「单步调试验证」（AGENTS #3）：rule_try 只回答「选不选得中」。
    """
    job = st.get_job(body.job_id)
    if not body.use_ai:
        # 免费段是纯计算（不发请求、不调模型），秒级返回，不值得起一个任务
        html, base_url, _result, kind, structured, _runtime = (
            debug_materials.debug_step_material(job, body.job_id, body.step))
        from core.autofill import autofill_detail
        return await asyncio.to_thread(autofill_detail, html, structured,
                                       step=body.step, material_kind=kind)
    # AI 段的材料由任务体自己取（含「这一步没有页面材料」时的修复分支，判据也在那）——
    # 这里不先取：握手那类错误从没有页面开始，提交层照旧判材料就永远 400 在闸外
    # （实测 2026-10-30 发发漫画：搜索段死于 TLS，点「AI 补全」连任务都提交不了）。
    # 材料在 debug 任务行里，任务体按 job_id 取（payload 里不放几十万字符的页面）。
    # `fields` 为空 = **整段补全**：字段清单由任务体的 `plan_stage` 按
    # `propose_fields(required_only=True)` 裁（判据一份）；这里不要把 `segment_fields`
    # 全表塞进去——可选字段会把模型问垮，也会让 tocUrl 这类导航元数据被乱补。
    fields = list(body.fields or [])
    return {"job_id": runner.submit(
        "agent_loop",
        {"debug_job_id": body.job_id, "step": body.step,
         "fields": fields, "keyword": body.keyword,
         "prev_job_id": body.prev_job_id})}

@router.post("/generate-source", status_code=202)
async def generate_source(body: GenerateSourceRequest):
    """**一键生成源**：给搜索页地址，四段逐步补全与验收（``kind="generate_source"``）。

    与 `/agent-loop` 的分工：那边补**一步**（要先把 debug 任务跑出来），这边从零跑
    **四段**（搜索 → 详情 → 目录 → 正文），任一段验收不过就停在那里并交回原因。

    立刻返回任务号：四段串起来几十秒到几分钟，过程走
    ``GET /api/jobs/{id}/stream``（事件里带 ``stage``），终态在 ``detail`` 的
    ``result_json``（含每段结论与长出来的源）。
    """
    from core.fetch import extract_keyword

    url = str(body.url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "url 要以 http:// 或 https:// 开头")
    site = str(body.site_url or "").strip()
    if not site:
        parts = urllib.parse.urlsplit(url)
        site = "%s://%s" % (parts.scheme, parts.netloc)
    source = {
        "bookSourceUrl": site,
        "bookSourceName": str(body.book_source_name or "").strip() or site,
        "bookSourceType": int(body.book_source_type or 0),
        "bookSourceGroup": "", "enabled": True,
        "searchUrl": "", "ruleSearch": {}, "ruleBookInfo": {},
        "ruleToc": {}, "ruleContent": {},
    }
    try:
        job_id = runner.submit("generate_source", {
            "url": url,
            "keyword": str(body.keyword or "").strip() or extract_keyword(url),
            "source": source,
            "timeout": int(body.timeout or 120),
        }, lane="jvm", lane_kind="debug")
    except runner.JvmLaneBusyError as exc:
        raise HTTPException(409, str(exc))
    return {"job_id": job_id, "kind": "generate_source",
            "events": "/api/jobs/%s/stream" % job_id}
