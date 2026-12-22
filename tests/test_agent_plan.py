# -*- coding: utf-8 -*-
"""首屏五格决策：缺口唯一、fix 与 probe 分栏、AI 只认合格材料。

判据一份在 `core/agent_plan`、中文句子在前端按码取词——所以这里除了判据，还钉两条
跨语言契约：**缺口码逐个有句子**、**动作种类逐个有按钮词**（AGENTS #22⑤ 的同一条原则：
两份清单没法共享代码，只能靠测试拦住「各改一边」）。
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import re
import unittest

from backend.api.rules import agent_plan
from backend.schemas import AgentPlanRequest
from core.agent_context import build_agent_context
from core.agent_plan import GAP_CODES, build_plan

ROOT = pathlib.Path(__file__).resolve().parent.parent
#: 消费侧的取词表（`/agent-plan` 的缺口码 → 中文句子）。它必须与 `GAP_CODES` 一一对应。
FRONTEND_PLAN = ROOT / "frontend" / "src" / "utils" / "agentPlan.js"

#: 口袋漫画那一步的真实形状：正文规则为空、页面判到 L3、本机引擎没有运行时材料。
#: `values_count` 是引擎给的事实（`planBody` 一直带它）：0 条 = 规则没选中任何节点。
POCKET_COMIC = {
    "layer": "L3",
    "target": {"step": "content", "want": "media", "rule_empty": True},
    "step": {"verdict": "unknown", "values_count": 0,
             "page_id": "p1", "url": "https://a.com/c/1"},
    "page": {"present": True, "has_wanted": False,
             "stats": {"links": 7, "images": 2, "images_with_src": 0}},
    "channel": "jvm",
    "signals": {"can_suggest": True, "llm_ready": True},
    "capabilities": {"jvm_debug": True},
}


#: 本机引擎跑不了的那一段（WebView 能力边界）：规则非空、页面在、取值 0——与
#: 「规则一条都没选中」形状相同，区别只在调用方给了 `webview_unsupported` 这个事实。
WEBVIEW_STEP = {
    "layer": "L2",
    "target": {"step": "toc", "want": "link", "rule_empty": False},
    "step": {"verdict": "fail", "values_count": 0,
             "page_id": "p1", "url": "https://a.com/toc"},
    "page": {"present": True, "has_wanted": True,
             "stats": {"links": 3, "images": 0, "images_with_src": 0}},
    "channel": "jvm",
    "signals": {"can_suggest": True, "llm_ready": True},
    #: 本机渲染能力在：取证走 jvm 的渲染形态（key 挂 webView），不是另开通道
    "capabilities": {"jvm_debug": True, "webview_runtime": True},
}


def plan_for(snapshot, **changes):
    data = dict(snapshot)
    data.update(changes)
    return build_plan(build_agent_context(data))


class RequestConditionTests(unittest.TestCase):
    """请求条件坏了（没渲染 / 解码失败 / 拦截页）：先说「换请求条件」，别说「改选择器」。

    2026-10-21 实测：同一条正文规则、只差 URL 上的 `{"webView":true}`——不带选项时层 L2、
    静态页 48KB、正文取不到；带上之后渲染成 218KB 的 DOM、正文取得到。所以这一档
    必须排在 `no_hit` / `fail_content` 之前，否则用户照着「改选择器」改一百遍也没用。
    """

    def _snapshot(self, **page):
        base = {"layer": "L2",
                "target": {"step": "content", "want": "text", "rule_empty": False},
                "step": {"verdict": "fail", "values_count": 0,
                         "page_id": "p1", "url": "https://a.com/c/1"},
                "page": {"present": True, "has_wanted": False,
                         "stats": {"links": 1, "images": 0, "images_with_src": 0}},
                "channel": "jvm", "signals": {"can_suggest": True, "llm_ready": True}}
        base["page"].update(page)
        return base

    def test_unrendered_content_page_asks_for_the_request_condition(self):
        plan = plan_for(self._snapshot(rendered=False))
        self.assertEqual(plan["gap"]["code"], "request_condition")
        self.assertEqual(plan["primary_action"]["kind"], "auto_fix")

    def test_decode_failure_takes_the_primary_action_over_selector_gaps(self):
        """输入条件坏了：先修请求条件，别让「没选中节点」抢走主动作。"""
        snap = self._snapshot()
        snap["step"] = {**snap["step"],
                        "detail": "ScriptException: Error: Malformed UTF-8 data"}
        plan = plan_for(snap)
        self.assertEqual(plan["gap"]["code"], "request_condition")
        self.assertEqual(plan["primary_action"]["kind"], "auto_fix")
        self.assertIn("no_hit", [g["code"] for g in plan["deferred_gaps"]])
        # 引擎常把脚本异常放在 values 而不是 detail：同一条判据也要看得到
        snap["step"] = {**self._snapshot()["step"],
                        "values": ["ScriptException: Error: Malformed UTF-8 data"]}
        self.assertEqual(plan_for(snap)["gap"]["code"], "request_condition")

    def test_blocked_page_asks_for_the_request_condition(self):
        """空层 + unsure = 拦截页：这一步要换请求头，不是改选择器。"""
        snap = self._snapshot()
        snap["layer"] = ""
        snap["page"]["unsure"] = "站点验证页"
        plan = plan_for(snap)
        self.assertEqual(plan["gap"]["code"], "request_condition")
        self.assertEqual(plan["primary_action"]["kind"], "auto_fix")

    def test_rendered_page_falls_through_to_the_selector_gap(self):
        """渲染过之后就不再是「缺渲染」：动作回到改规则那一族。"""
        plan = plan_for(self._snapshot(rendered=True))
        self.assertNotEqual(plan["gap"]["code"], "request_condition")

    def test_a_failed_render_keeps_its_own_reason(self):
        """渲染试过但失败（浏览器不可用等）：不冒充「没走渲染」——原因另有出处。"""
        plan = plan_for(self._snapshot(rendered=False, render_reason="browser_unavailable"))
        self.assertNotEqual(plan["gap"]["code"], "request_condition")

    def test_reading_nothing_is_not_a_render_fact(self):
        """读不到渲染事实（老结果）时不给这一档：不知道 ≠ 没渲染。"""
        plan = plan_for(self._snapshot())
        self.assertNotEqual(plan["gap"]["code"], "request_condition")


class DecisionGapTests(unittest.TestCase):

    def test_webview_unsupported_wins_over_rule_gaps_and_probes(self):
        """本机跑不了的这一段：给「取证补足」，不给「改规则」。

        它的语义与 `no_url` / `runtime_missing` 同族（本机引擎拿不到材料），所以必须
        排在 `no_hit` 之前——否则界面会说「改选择器」，用户照着改还是跑不了这一段。
        """
        plan = plan_for(WEBVIEW_STEP, webview_unsupported=True)
        self.assertEqual(plan["gap"]["code"], "webview_unsupported")
        # 本机渲染就是 jvm 通道的渲染形态：key 挂 webView，不另开通道
        self.assertEqual(plan["primary_action"]["kind"], "debug")
        self.assertTrue(plan["primary_action"]["render"])
        self.assertIn("no_hit", [g["code"] for g in plan["deferred_gaps"]],
                      "规则类缺口要降级进折叠，不许抢主动作")

    def test_no_probe_channel_is_said_not_offered(self):
        """没有可用的取证能力：不给点了没用的按钮，给原因。"""
        plan = plan_for(WEBVIEW_STEP, webview_unsupported=True, capabilities={})
        self.assertEqual(plan["primary_action"]["kind"], "human")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"],
                         "webview_unsupported")

    def test_missing_local_render_capability_gets_no_probe(self):
        """本机渲染能力不具备：不给点了没用的按钮，给原因。"""
        plan = plan_for(WEBVIEW_STEP, webview_unsupported=True,
                        capabilities={"jvm_debug": True})
        self.assertEqual(plan["primary_action"]["kind"], "human")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"],
                         "webview_unsupported")

    def test_webview_unsupported_absent_means_no_such_gap(self):
        """没给这个事实就不许出现（读不到 ≠ 有，AGENTS #12），按原来的判据走。"""
        plan = plan_for(WEBVIEW_STEP)
        self.assertEqual(plan["gap"]["code"], "no_hit")

    def test_rule_empty_is_the_global_prefix(self):
        """规则为空压过一切：只留一条缺口，且不给取证、不给 AI。"""
        plan = plan_for(POCKET_COMIC)
        self.assertEqual(plan["gap"]["code"], "rule_missing")
        self.assertEqual([g["code"] for g in plan["deferred_gaps"]],
                         ["runtime_missing"])
        self.assertEqual(plan["primary_action"]["kind"], "ai_assist",
                         "规则缺失正是 AI 补全要补的，不被规则空本身挡住")
        self.assertEqual(plan["primary_action"]["mode"], "model")
        self.assertTrue(plan["primary_action"]["uses_model"])
        self.assertFalse(plan["primary_action"]["replace_existing"])

    def test_rule_empty_also_routes_to_editing_the_rule(self):
        """层策略也必须先认这一档：不然 L3 上会给出「先取运行时材料」。"""
        plan = plan_for(POCKET_COMIC)
        self.assertEqual(plan["action"], "edit_rule")
        self.assertEqual(plan["reason_code"], "rule_missing")

    def test_one_gap_only(self):
        plan = plan_for(POCKET_COMIC)
        codes = [plan["gap"]["code"]] + [g["code"] for g in plan["deferred_gaps"]]
        self.assertEqual(len(codes), len(set(codes)))

    def test_runtime_gap_routes_to_ai_assist_when_available(self):
        """运行时缺口在模型可用时落成 AI 补全；取证不占主动作位。"""
        plan = plan_for(POCKET_COMIC, layer="L2",
                        target={"step": "search", "want": "list"},
                        page={"present": True, "has_wanted": True},
                        capabilities={"jvm_debug": True, "webview_runtime": True})
        self.assertEqual(plan["gap"]["code"], "runtime_missing")
        self.assertEqual(plan["primary_action"]["kind"], "ai_assist")
        self.assertEqual(plan["primary_action"]["target"], "layer")

    def test_non_jvm_channel_gets_no_probe(self):
        """只有本机引擎能执行取证动作。"""
        plan = plan_for(POCKET_COMIC, layer="L2", channel="other",
                        target={"step": "search", "want": "list"},
                        page={"present": True, "has_wanted": True},
                        step={"verdict": "unknown"})
        self.assertEqual(plan["gap"]["code"], "unknown")
        self.assertEqual(plan["primary_action"]["kind"], "human")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"], "unknown")

    def test_l5_fix_is_login_not_webjs(self):
        plan = plan_for(POCKET_COMIC, layer="L5",
                        target={"step": "content", "want": "text"},
                        page={"present": True, "has_wanted": True})
        self.assertEqual(plan["gap"]["code"], "runtime_missing")
        self.assertEqual(plan["primary_action"]["target"], "login")

    def test_candidate_takes_the_primary_action(self):
        """L1 上规则取不中：走 AI 补全，不让旧候选动作抢主动作。"""
        plan = plan_for(POCKET_COMIC, layer="L1",
                        target={"step": "search", "want": "list"},
                        page={"present": True, "has_wanted": True},
                        candidates=[{"rule": ".books .item@tag.a@href"}])
        self.assertEqual(plan["gap"]["code"], "no_hit")
        self.assertEqual(plan["primary_action"]["kind"], "ai_assist")

    def test_stale_says_rerun_first(self):
        plan = plan_for({"layer": "L1", "target": {"step": "search", "want": "list"},
                         "step": {"verdict": "pass", "stale": True},
                         "channel": "jvm",
                         "page": {"present": True, "has_wanted": True}})
        self.assertEqual(plan["gap"]["code"], "stale")
        self.assertEqual(plan["primary_action"]["kind"], "rerun")

    def test_missing_facts_are_not_read_as_false(self):
        """没给的事实不当成假（AGENTS #12）。

        空上下文 = 这一步还没跑过：唯一说得出口的缺口是 no_engine（下一步是
        跑调试），引擎侧事实缺口（页面没记录等）不得出现——「还没跑」不是
        「引擎没记录」。
        """
        plan = build_plan(build_agent_context({}))
        self.assertEqual(plan["gap"]["code"], "no_engine")
        self.assertEqual(plan["primary_action"]["kind"], "debug")
        self.assertEqual(
            [g["code"] for g in plan["deferred_gaps"]],
            [], "引擎侧事实缺口不该在「还没跑」时出场")

    def test_not_yet_run_suppresses_engine_side_fact_gaps(self):
        """截图那个形状：规则空 + 没跑过 + 页面观测全空。

        主缺口是 no_engine（先跑一次调试），rule_missing 降级进折叠；
        page_not_recorded 不得出场（page_id 空是因为还没跑）。
        """
        plan = plan_for(POCKET_COMIC, step={"verdict": "", "values_count": 0})
        self.assertEqual(plan["gap"]["code"], "no_engine")
        self.assertEqual(plan["primary_action"]["kind"], "debug")
        codes = [g["code"] for g in plan["deferred_gaps"]]
        self.assertIn("rule_missing", codes, "规则确实空，降级进折叠而不是消失")
        self.assertNotIn("page_not_recorded", codes)

    def test_every_layer_gets_a_full_five_slot_plan(self):
        """L1–L4 都要能填满五格：**填不出格是缺陷**，不是可接受的空。"""
        materials = {
            "L1": ("static_html", "readable"),
            "L2": ("static_html", "needs_render"),
            "L3": ("static_html", "needs_render"),
            "L4": ("static_html", "needs_render"),
        }
        for layer in ("L1", "L2", "L3", "L4"):
            with self.subTest(layer=layer):
                kind, verdict = materials[layer]
                plan = plan_for(POCKET_COMIC, layer=layer,
                                target={"step": "search", "want": "list"},
                                page={"present": True, "has_wanted": True},
                                material_kind=kind, material_verdict=verdict)
                for key in ("gap", "deferred_gaps", "primary_action", "action"):
                    self.assertIn(key, plan, "%s 缺格：%s" % (layer, key))
                self.assertIsNotNone(plan["gap"], "%s 应当给得出缺口" % layer)
                self.assertIsNotNone(plan["primary_action"],
                                     "%s 应当给得出主动作" % layer)

    def test_unusable_segment_with_readable_material_regenerates_stage(self):
        """材料可读但这一段没产出可用结果：条数缺失时不伪造 no_hit，动作是重新生成此段。"""
        for count, code in ((0, "no_hit"), (2, "fail_content"),
                            (None, "fail_content")):
            with self.subTest(count=count):
                step = {"verdict": "pass", "stage_usable": False,
                        "stage_reason": "解析出的条目指向站点首页",
                        "page_id": "p1", "url": "https://a.com/s"}
                if count is not None:
                    step["values_count"] = count
                plan = plan_for({
                    "layer": "L1",
                    "target": {"step": "search", "want": "list", "rule_empty": False},
                    "step": step,
                    "page": {"present": True, "has_wanted": True},
                    "material_kind": "static_html", "material_verdict": "readable",
                    "channel": "jvm",
                    "signals": {"can_suggest": True, "llm_ready": True},
                })
                self.assertEqual(plan["gap"]["code"], code)
                self.assertEqual(plan["primary_action"]["kind"], "ai_assist")
                self.assertTrue(plan["primary_action"]["replace_existing"],
                                "旧规则不可用 + 材料可读 → AI 补全整段替换")

    def test_unsettled_render_only_asks_to_wait_and_rerun(self):
        """渲染未稳定 = 观测不完整：不许据此判无节点，也不许断言规则要重写。"""
        plan = plan_for({
            "layer": "L3",
            "target": {"step": "content", "want": "media", "rule_empty": False},
            "step": {"verdict": "fail", "values_count": 0, "stage_usable": False,
                     "stage_reason": "取到 0 条", "page_id": "p1",
                     "url": "https://a.com/c/1"},
            "page": {"present": True, "has_wanted": False, "rendered": True,
                     "render_settled": False, "settle_reason": "mutation",
                     "settle_idle_ms": 120},
            "material_kind": "rendered_dom", "material_verdict": "readable",
            "channel": "jvm",
            "signals": {"can_suggest": True, "llm_ready": True},
            "capabilities": {"jvm_debug": True},
        })
        self.assertEqual(plan["gap"]["code"], "render_unsettled")
        self.assertEqual(plan["primary_action"]["kind"], "rerun")
        codes = [plan["gap"]["code"]] + [g["code"] for g in plan["deferred_gaps"]]
        for forbidden in ("no_hit", "fail_content", "runtime_missing",
                          "request_condition"):
            self.assertNotIn(forbidden, codes)


class AiMaterialTests(unittest.TestCase):

    def test_l1_static_page_is_a_qualified_material(self):
        plan = plan_for(POCKET_COMIC, layer="L1", target={"step": "search", "want": "list"},
                        page={"present": True, "has_wanted": True},
                        step={"verdict": "unknown", "values_count": 0},
                        material_kind="static_html", material_verdict="readable")
        self.assertEqual(plan["primary_action"]["kind"], "ai_assist")
        self.assertTrue(plan["primary_action"]["uses_model"])

    def test_unrendered_material_is_not_qualified(self):
        plan = plan_for(POCKET_COMIC, layer="L1",
                        target={"step": "search", "want": "list"},
                        page={"present": True, "has_wanted": True},
                        material_kind="fetched_html", material_verdict="readable")
        self.assertEqual(plan["primary_action"]["kind"], "human")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"],
                         "material_mismatch")

    def test_rendered_l2_l3_readable_dom_is_qualified(self):
        """渲染后的 L2/L3 DOM 是可读材料：不按层码拒绝，也不再报运行时缺口。"""
        for layer in ("L2", "L3"):
            with self.subTest(layer=layer):
                plan = plan_for(POCKET_COMIC, layer=layer,
                                target={"step": "content", "want": "media",
                                        "rule_empty": False},
                                step={"verdict": "unknown", "values_count": 1,
                                      "page_id": "p1", "url": "https://a.com/c/1"},
                                page={"present": True, "has_wanted": True},
                                material_kind="rendered_dom", material_verdict="readable")
                self.assertEqual(plan["gap"]["code"], "fail_content")
                self.assertNotEqual(plan["gap"]["code"], "runtime_missing")

    def test_missing_model_is_a_setting_problem_not_a_material_one(self):
        plan = plan_for(POCKET_COMIC, layer="L1", target={"step": "search", "want": "list"},
                        page={"present": True, "has_wanted": True},
                        signals={"can_suggest": True, "llm_ready": False})
        self.assertEqual(plan["primary_action"]["kind"], "edit")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"], "no_model")

    def test_login_wall_blocks_ai_before_the_model_check(self):
        plan = plan_for(POCKET_COMIC, layer="L1", target={"step": "search", "want": "list"},
                        page={"present": True, "has_wanted": True},
                        signals={"can_suggest": True, "llm_ready": True,
                                 "login_wall": True})
        self.assertEqual(plan["primary_action"]["kind"], "human")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"], "login_wall")


def _job_row(source, result):
    return {"payload": json.dumps({"source": source}, ensure_ascii=False),
            "result_json": json.dumps(result, ensure_ascii=False)}


class _JobStore:
    def __init__(self, job):
        self.job = job

    def get_job(self, _job_id):
        return self.job


class AgentPlanRouteTests(unittest.TestCase):

    def test_endpoint_reads_job_facts_and_keeps_webview_capabilities(self):
        """端点只收引用与草稿：材料、webview_unsupported 都从任务行归因。"""
        source = {
            "bookSourceUrl": "https://a.com", "bookSourceType": 2,
            "ruleSearch": {"bookUrl": "class.a@href"},
            "ruleBookInfo": {"tocUrl": ""},
            "ruleToc": {"chapterList": "class.ch", "chapterName": "tag.a@text",
                        "chapterUrl": "tag.a@href"},
        }
        result = {
            "source": "jvm",
            "steps": [{"name": "toc", "verdict": "fail", "detail": "",
                       "page_id": "p1", "url": "https://a.com/toc",
                       "structured": {}}],
            "pages": [{"id": "p1", "url": "https://a.com/toc",
                       "html": "<html>x</html>", "rendered": False,
                       "page_layer": {"layer": "L2", "has_wanted": True, "evidence": [],
                                      "login_marker": "",
                                      "stats": {"links": 3, "images": 0,
                                                "images_with_src": 0}}}],
            "webview_unsupported": [{"phase": "debug", "url": "https://a.com/toc",
                                     "code": "unsupported_is_rule"}],
        }
        body = AgentPlanRequest(
            debug_job_id="j1", step="toc", source=source,
            capabilities={"jvm_debug": True, "webview_runtime": True},
            model_available=True)
        out = asyncio.run(agent_plan(body, st=_JobStore(_job_row(source, result))))
        self.assertEqual(out["gap"]["code"], "webview_unsupported")
        self.assertEqual(out["primary_action"]["kind"], "debug")
        self.assertTrue(out["primary_action"]["render"])

    def test_draft_rule_change_marks_the_job_stale(self):
        job_source = {
            "bookSourceUrl": "https://a.com", "bookSourceType": 0,
            "ruleToc": {"chapterList": "class.old", "chapterName": "tag.a@text",
                        "chapterUrl": "tag.a@href"},
        }
        draft = {**job_source,
                 "ruleToc": {**job_source["ruleToc"], "chapterList": "class.new"}}
        result = {
            "source": "jvm",
            "steps": [{"name": "toc", "verdict": "pass", "detail": "",
                       "page_id": "p1", "url": "https://a.com/toc", "values": [],
                       "structured": {
                           "chapter_list": ["第1章", "第2章", "第3章"],
                           "chapters": [{"chapter_name": "第1章",
                                         "chapter_url": "https://a.com/1"}],
                           "total": 3, "truncated": False}}],
            "pages": [{"id": "p1", "url": "https://a.com/toc",
                       "html": "<html>" + "<a href='/1'>1</a>" * 3 + "</html>",
                       "rendered": False,
                       "page_layer": {"layer": "L1", "has_wanted": True, "evidence": [],
                                      "login_marker": "",
                                      "stats": {"links": 3, "images": 0,
                                                "images_with_src": 0, "text_len": 300}}}],
        }
        body = AgentPlanRequest(debug_job_id="j1", step="toc", source=draft,
                                model_available=True)
        out = asyncio.run(agent_plan(body, st=_JobStore(_job_row(job_source, result))))
        self.assertEqual(out["gap"]["code"], "stale")
        self.assertEqual(out["primary_action"]["kind"], "rerun")

    def test_without_job_reference_the_answer_is_no_engine(self):
        body = AgentPlanRequest(
            step="content", source={"ruleContent": {"content": "tag.p@text"}},
            model_available=True)
        out = asyncio.run(agent_plan(body, st=_JobStore(None)))
        self.assertEqual(out["gap"]["code"], "no_engine")
        self.assertEqual(out["primary_action"]["kind"], "debug")

    def test_swept_or_step_missing_job_is_no_engine_not_404(self):
        """任务行已清理 / 结果里没有该步：都按「没有引擎事实」处理，不抛 404。"""
        source = {"ruleContent": {"content": "tag.p@text"}}
        for job in (None, {"payload": "{}", "result_json": json.dumps(
                {"steps": [{"name": "search", "verdict": "pass"}], "pages": []})}):
            with self.subTest(job=bool(job)):
                body = AgentPlanRequest(debug_job_id="gone", step="content",
                                        source=source, model_available=True)
                out = asyncio.run(agent_plan(body, st=_JobStore(job)))
                self.assertEqual(out["gap"]["code"], "no_engine")

    def test_endpoint_carries_unsettled_render_fact_to_plan(self):
        source = {
            "bookSourceUrl": "https://a.com", "bookSourceType": 0,
            "ruleToc": {"chapterList": "class.ch", "chapterName": "tag.a@text",
                        "chapterUrl": "tag.a@href"},
        }
        result = {
            "source": "jvm",
            "steps": [{"name": "toc", "verdict": "fail", "detail": "",
                       "page_id": "p1", "url": "https://a.com/toc",
                       "structured": {}}],
            "pages": [{"id": "p1", "url": "https://a.com/toc",
                       "html": "<html>x</html>", "rendered": True,
                       "render_js": False, "render_settled": False,
                       "settle_reason": "mutation", "settle_idle_ms": 120,
                       "page_layer": {"layer": "L2", "has_wanted": True,
                                      "evidence": [], "login_marker": "",
                                      "stats": {"links": 3, "images": 0,
                                                "images_with_src": 0}}}],
        }
        body = AgentPlanRequest(
            debug_job_id="j1", step="toc", source=source,
            capabilities={"jvm_debug": True}, model_available=True)
        out = asyncio.run(agent_plan(body, st=_JobStore(_job_row(source, result))))
        self.assertEqual(out["gap"]["code"], "render_unsettled")
        self.assertEqual(out["primary_action"]["kind"], "rerun")


class ScriptFailurePlanTests(unittest.TestCase):
    def _script_snapshot(self, *, llm_ready=True):
        return {
            "layer": "L1",
            "target": {"step": "search", "want": "list", "rule_empty": False},
            "step": {"verdict": "fail", "detail":
                     'com.script.ScriptException: ReferenceError: "put" is not defined',
                     "page_id": "", "url": ""},
            "page": {"present": False},
            "channel": "jvm",
            "signals": {"can_suggest": False, "llm_ready": llm_ready},
            "capabilities": {"jvm_debug": True},
        }

    def test_script_error_uses_ai_repair_without_page_material(self):
        plan = plan_for(self._script_snapshot())
        self.assertEqual(plan["gap"]["code"], "script_error")
        self.assertIn("ReferenceError", plan["gap"].get("detail", ""))
        self.assertEqual(plan["primary_action"]["kind"], "ai_assist")
        self.assertEqual(plan["primary_action"]["target"], "script")
        self.assertTrue(plan["primary_action"]["uses_model"])

    def test_script_error_without_model_falls_back_to_edit(self):
        plan = plan_for(self._script_snapshot(llm_ready=False))
        self.assertEqual(plan["gap"]["code"], "script_error")
        self.assertEqual(plan["primary_action"]["kind"], "edit")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"], "no_model")

    def test_engine_self_error_is_engine_error_not_no_engine(self):
        plan = build_plan(build_agent_context({
            "engine_error": "本机引擎一条事件都没收到：Koin missing"}))
        self.assertEqual(plan["gap"]["code"], "engine_error")
        self.assertIn("Koin missing", plan["gap"].get("detail", ""))
        self.assertEqual(plan["primary_action"]["kind"], "human")
        self.assertEqual(plan["primary_action"]["blocked_reason_code"], "engine_error")
        self.assertNotIn("no_engine", [g["code"] for g in plan["deferred_gaps"]])


class FrontendWordTableParityTests(unittest.TestCase):
    """跨语言契约：后端出的**缺口码**，前端消费方必须逐项覆盖。

    2026-10-16 工作台减法时前端没有消费方（`debugDecision.js` 已删），那轮只钉了后端
    自洽；2026-10-22 正文那一格接上 `/agent-plan` 之后消费方回来了
    （`frontend/src/utils/agentPlan.js` 的 `GAP_TEXT`），所以这里按当初的说法补词表契约。

    两个方向都要钉：**缺一条** → 用户看到一串英文码；**多一条** → 那是对端删了码而词表
    没跟（误导比缺失更坏：界面照样说得头头是道）。
    """

    def test_every_gap_code_has_a_sentence_on_the_consumer_side(self):
        text = FRONTEND_PLAN.read_text(encoding="utf-8")
        block = text.split("const GAP_TEXT = {", 1)
        self.assertEqual(len(block), 2, "前端取词表不见了：判据没了消费方")
        body = block[1].split("\n};", 1)[0]
        keys = set(re.findall(r"^\s*([a-z_]+):", body, re.M))
        self.assertEqual(keys, set(GAP_CODES),
                         "缺口码表两侧漂了：改一边就得改另一边（权威在 core/agent_plan.py）")

    def test_gap_codes_stay_self_consistent(self):
        self.assertTrue(GAP_CODES, "缺口码表不应为空")


class ExecutionActionParityTests(unittest.TestCase):
    """执行动作词表的后端自洽：路由动作 ↔ 执行 kind ↔ 预算类。

    ``core/agent_actions`` 是权威。前端执行侧词表（`debugAction.ACTION_KINDS` /
    `agentBudget.js`）已随诊断卡退场删除；Agent 消费方重接时按同一原则补回契约。
    """

    def test_router_actions_are_all_known(self):
        """路由返回的每个 action 都在权威表里：拼写漂移当场红。"""
        from core import agent_actions

        for action in agent_actions.ACTIONS:
            self.assertIn(action, agent_actions.ACTION_BUDGET,
                          "路由动作缺预算类：%s" % action)

    def test_budget_classes_are_a_closed_vocabulary(self):
        """预算类只有三种：evidence-budget 的执行者按它计数，多一种就多一种漏计。"""
        from core import agent_actions

        for action, budget in agent_actions.ACTION_BUDGET.items():
            self.assertIn(budget, ("free", "evidence", "model_call"),
                          "%s 的预算类不在词表内：%s" % (action, budget))

    def test_execution_budget_expands_every_route_action(self):
        from core import agent_actions

        for action, kinds in agent_actions.EXECUTION_ACTIONS.items():
            # inspect_runtime / ask_user / stop_unsupported / autofill_propose
            # 这类「交模型/交人工/终止/观察」的动作没有执行 kind 是合法的：
            # 它们不落到调试动作链上（autofill_propose 是循环的观察入口，
            # 结果直接回 Agent，不走调试动作链）。
            if action in ("inspect_runtime", "ask_user", "stop_unsupported",
                          "autofill_propose"):
                continue
            self.assertTrue(kinds, "路由动作 %s 没有展开出执行 kind" % action)

    def test_model_call_actions_are_exactly_the_spending_ones(self):
        """发模型请求的动作与「花钱须显式触发」的边界对齐：不多、不少。"""
        from core import agent_actions

        spending = sorted(a for a, b in agent_actions.ACTION_BUDGET.items()
                          if b == "model_call")
        self.assertEqual(spending, ["suggest_api_rule", "suggest_rule"])


if __name__ == "__main__":
    unittest.main()
