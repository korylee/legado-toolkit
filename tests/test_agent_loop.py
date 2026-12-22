# -*- coding: utf-8 -*-
"""Agent 循环编排的离线测试：提议/自查的决策逻辑，不真调模型与引擎。

`suggest` 与 `rule_try` 都通过 monkeypatch 注入假实现——这里只验循环的
预算纪律、失败原因的透传，以及「可用的提议升格为普通建议」的判据
（AGENTS #3 的执行侧）。"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from core import agent_loop, agent_actions
from tests.support import (
    DETAIL_HTML as HTML,
    SOURCE,
    fake_rule_try as _patch_try,
    fake_suggest as _patch_suggest,
    one_step_job,
)


class AgentLoopTests(unittest.TestCase):

    def test_good_proposal_keeps_try_result(self):
        """提议经自查取到值：**升格为普通建议**（rule 落位）并带 try_result——
        前端的写入只认 rule，AI 行不能另开一条路径。"""
        with mock.patch("core.repair.suggest.suggest", _patch_suggest()), \
             mock.patch("core.rule_try.rule_try",
                        _patch_try([{"ok": True, "values": ["甲书"], "count": 1,
                                     "error": ""}])):
            out = agent_loop.run_loop_sync(HTML, {}, SOURCE, "http://x", "bookUrl")
        rows = {r["field"]: r for r in out["fields"]}
        self.assertEqual(rows["name"]["ai"]["rule"], "class.title@text")
        self.assertEqual(rows["name"]["rule"], "class.title@text",
                         "可用的提议要落成 rule——否则前端写入路径读不到")
        self.assertNotIn("ref_only", rows["name"])
        self.assertTrue(rows["name"]["try_result"]["ok"])
        self.assertGreater(out["budget"]["model_calls"], 0)
        self.assertFalse(out["budget"]["model_limit_reached"], "三族各一次，没超预算")
        # 预算按字段数给（详情段 8 个字段 ≥ 每字段 3 次），每个字段第一条候选就中
        # 的正常路径**不该触顶**——触顶会把「没来得及验」写成「没选中」（判据在
        # `core.agent_actions.rule_try_budget`）。
        self.assertFalse(out["budget"]["try_limit_reached"])

    def test_rejected_examples_reach_model_prompt_on_retry(self):
        prompts = []

        class FakeClient:
            enabled = True

            async def chat(self, system, prompt, temperature=None):
                prompts.append(prompt)
                return '{"fields": []}'

        rejected = [{"rule": "class.wrong@text", "count": 2,
                     "samples": ["错误样本"]}]
        with mock.patch("core.repair.llm.LLMClient", FakeClient), \
             mock.patch("core.agent_loop._candidates_for_ai", return_value=[]):
            for examples in (None, rejected):
                asyncio.run(agent_loop.run_loop(
                    HTML, {}, SOURCE, "http://x", "bookUrl", fields=["name"],
                    rejected=examples))

        self.assertEqual(len(prompts), 2)
        self.assertNotIn("class.wrong@text", prompts[0])
        self.assertIn("class.wrong@text", prompts[1])
        self.assertIn("选中 2 条", prompts[1])
        self.assertIn("错误样本", prompts[1])

    def test_empty_model_candidates_preserve_field_reason(self):
        class FakeClient:
            enabled = True

            async def chat(self, system, prompt, temperature=None):
                return '{"fields":[{"field":"name","candidates":[],"reason":"缺少目标材料"}]}'

        with mock.patch("core.repair.llm.LLMClient", FakeClient), \
             mock.patch("core.agent_loop._candidates_for_ai", return_value=[]):
            out = asyncio.run(agent_loop.run_loop(
                HTML, {}, SOURCE, "http://x", "bookUrl", fields=["name"]))
        self.assertEqual(out["fields"][0]["reason"], "缺少目标材料")

    def test_model_stop_reason_reaches_the_caller(self):
        """模型没配/失败：原因在 budget.model_stop 里，**不冒充「次数已用完」**
        （AGENTS #4：原因要一路走到用户眼前）；整段停了就不为后面的族再花钱。"""
        async def fake(_ctx):
            return {"llm": "off", "fields": {},
                    "error": "没有可用的模型：到「设置 → 模型」配置一个"}

        with mock.patch("core.repair.suggest.suggest", fake):
            out = agent_loop.run_loop_sync(HTML, {}, SOURCE, "http://x", "bookUrl")
        self.assertIn("没有可用的模型", out["budget"]["model_stop"])
        self.assertFalse(out["budget"]["model_limit_reached"], "一次调用都没花，不是「用完」")
        self.assertEqual(out["budget"]["model_calls"], 0)

    def test_failed_proposals_leave_no_rule_text(self):
        """提议全不中：该行**不带规则文本**，只留一句原因——已知不可用的规则
        落进输入框等于让用户先信一次假的。"""
        async def fake(ctx):
            return {"llm": "ok",
                    "fields": {f["field"]: [{"rule": "class.不存在@text", "why": "w"}]
                               for f in ctx.get("fields") or []}}

        with mock.patch("core.repair.suggest.suggest", fake), \
             mock.patch("core.rule_try.rule_try",
                        _patch_try([{"ok": False, "values": [], "count": 0,
                                     "error": "0 条"}])), \
             mock.patch("core.agent_loop._candidates_for_ai", lambda html, kind: []):
            out = agent_loop.run_loop_sync(HTML, {}, SOURCE, "http://x", "bookUrl")
        rows = {r["field"]: r for r in out["fields"]}
        self.assertNotIn("rule", rows["name"], "验不过就不出规则文本")
        self.assertNotIn("ai", rows["name"])
        self.assertTrue(rows["name"].get("ai_failed"))
        self.assertIn("都没选中", rows["name"].get("reason") or "")

    def test_fields_filter_limits_the_loop(self):
        """``fields`` 限制提议范围：单字段「AI 重议」只影响那一个字段。"""
        with mock.patch("core.repair.suggest.suggest", _patch_suggest()), \
             mock.patch("core.rule_try.rule_try",
                        _patch_try([{"ok": True, "values": ["甲书"], "count": 1,
                                     "error": ""}])):
            out = agent_loop.run_loop_sync(HTML, {}, SOURCE, "http://x",
                                           "bookUrl", fields=["author"])
        rows = {r["field"]: r for r in out["fields"]}
        self.assertEqual(set(rows), {"author"}, "过滤后只剩请求的字段")
        self.assertEqual(rows["author"]["rule"], "class.title@text")

    def test_bad_proposal_is_swapped_for_candidate(self):
        """提议取不到值：换候选头名；换的还取不到才不出规则文本。"""
        results = [
            {"ok": False, "values": [], "count": 0, "error": "0 条"},
            {"ok": True, "values": ["甲书"], "count": 1, "error": ""},
        ]
        with mock.patch("core.repair.suggest.suggest",
                        _patch_suggest("class.不存在@text")), \
             mock.patch("core.rule_try.rule_try", _patch_try(results)), \
             mock.patch("core.agent_loop._candidates_for_ai",
                        lambda html, kind: [{"rule": "class.title@text"}]):
            out = agent_loop.run_loop_sync(HTML, {}, SOURCE, "http://x", "bookUrl")
        rows = {r["field"]: r for r in out["fields"]}
        self.assertEqual(rows["name"]["ai"]["rule"], "class.title@text")
        self.assertIn("候选头名", rows["name"]["ai"]["why"])

    def test_try_budget_lands_pending_engine_instead_of_failing(self):
        """rule_try 预算尽：**不是「验不过」**——规则照落、标 pending_engine，
        原因码 `rule_try_budget`，budget 仍记触顶。

        「没验」不许冒充「验了不对」（AGENTS #4）：原先这里返回 None，上层把行写成
        「轻量验证都没选中」，用户看不出是预算用完。
        """
        results = [{"ok": True, "values": ["v"], "count": 1, "error": ""}]
        with mock.patch("core.repair.suggest.suggest", _patch_suggest()), \
             mock.patch("core.rule_try.rule_try", _patch_try(results)):
            with mock.patch.object(agent_actions, "rule_try_budget", lambda n: 0):
                out = agent_loop.run_loop_sync(HTML, {}, SOURCE, "http://x",
                                               "bookUrl")
        self.assertTrue(out["budget"]["try_limit_reached"])
        rows = [r for r in out["fields"] if r.get("rule")]
        self.assertTrue(rows)
        self.assertTrue(all(r.get("pending_engine") for r in rows))
        self.assertTrue(all(
            (r.get("try_result") or {}).get("reason_code") == "rule_try_budget"
            for r in rows))
        self.assertFalse([r for r in out["fields"] if r.get("ai_failed")])

    def test_model_budget_never_drops_a_field_family(self):
        """预算按**实际族数**给：写死成 3 会把第四族静默砍掉。

        实测（2026-10-27 发发漫画）：搜索步有四族（list/link/text/media），预算 3 时
        `text` 族（含 `name`）压根没被问到，而引擎的 `BookList` 没书名就不建条目
        → `total=0` → 整段恒判失败。所以预算的下限是族数，不是那个常量。
        """
        self.assertEqual(agent_actions.model_calls_budget(["list", "link", "text", "media"]), 4)
        # 族数少时仍守常量那个下限（一次点击至少能问几族）
        self.assertEqual(agent_actions.model_calls_budget(["text"]),
                         agent_actions.MODEL_CALLS_PER_TURN)
        # 有容器的段并成一套问：组键是 entries，一次调用就够，不该被判预算不足
        self.assertEqual(agent_actions.model_calls_budget(["entries"]),
                         agent_actions.MODEL_CALLS_PER_TURN)


class StageAssistantRouteTests(unittest.TestCase):
    """`/rules/stage-assistant`：阶段助手唯一入口（提交成 stage_assistant 任务，走 JVM lane）。

    字段范围由请求的 ``fields`` 给出（空 = 本段全部可补字段），没有 use_ai /
    replace_existing 这类模式开关；端点不调模型、不跑引擎。
    """

    def _call(self, **over):
        from backend.api.rules import stage_assistant
        from backend.schemas import StageAssistantRequest

        calls = {"submit": []}

        def fake_submit(kind, payload=None, **kw):
            calls["submit"].append((kind, payload or {}, kw))
            return "job-1"

        body = dict(source={"bookSourceUrl": "https://x"}, stage="bookUrl",
                    debug_job_id="j1", keyword="我", timeout=5)
        body.update(over)
        with mock.patch("backend.api.rules.runner.submit", fake_submit):
            out = asyncio.run(stage_assistant(StageAssistantRequest(**body)))
        return out, calls

    def test_stage_assistant_submits_a_job_on_jvm_lane(self):
        out, calls = self._call()
        self.assertEqual(len(calls["submit"]), 1)
        kind, payload, kw = calls["submit"][0]
        self.assertEqual(kind, "stage_assistant")
        self.assertEqual(payload.get("debug_job_id"), "j1")
        self.assertEqual(payload.get("stage"), "bookUrl")
        self.assertEqual(payload.get("source"), {"bookSourceUrl": "https://x"})
        self.assertEqual(kw.get("lane"), "jvm")
        self.assertEqual(kw.get("lane_kind"), "debug")
        self.assertNotIn("replace_existing", payload)
        self.assertEqual(out.get("job_id"), "job-1")
        self.assertEqual(out.get("kind"), "stage_assistant")

    def test_stage_assistant_validates_source_stage_and_fields(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as bad_stage:
            self._call(stage="nope")
        self.assertEqual(bad_stage.exception.status_code, 400)
        with self.assertRaises(HTTPException) as bad_source:
            self._call(source={})
        self.assertEqual(bad_source.exception.status_code, 400)
        _out, calls = self._call(fields=["author"])
        self.assertEqual(calls["submit"][0][1].get("fields"), ["author"])

if __name__ == "__main__":
    unittest.main()