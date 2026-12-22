# -*- coding: utf-8 -*-
"""AI 补全任务（``kind="stage_assistant"``）的断言：过程写事件、调用写账本。

钉住的是「为什么它必须是个任务」那两条：**逐字段过程**要能从事件账本读出来
（界面吃流就有真进度），**模型调用的输入输出**要能从 ``llm.jsonl`` 按行号取回
（排查「它为什么这么说」）。模型与引擎都是假件，不联网。
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from backend.jobs import stage_assistant_job
from backend.jobs.engine_verify import WebViewOutcome
from tests.support import (
    SOURCE,
    fake_rule_try,
    fake_suggest,
    job_store,
    one_step_job,
)

HTML = """<html><body><h1 class="title">甲书</h1></body></html>"""


def _store(*, html=HTML):
    return one_step_job(html, structured={"name": "甲书"})


def _patch_suggest(rule="class.title@text"):
    """假模型：带上调用账本要的字（model / prompt / response / usage）。"""
    return fake_suggest(rule, model="fake", response="{\"fields\":[]}",
                        usage={"prompt_tokens": 7})


def _patch_try():
    return fake_rule_try([{"ok": True, "values": ["甲书"], "count": 1, "error": ""}])


class StageAssistantJobTests(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.run_dir = self.tmp / "agent-job1"
        patcher = mock.patch.object(stage_assistant_job, "run_dir_of",
                                    lambda _job_id: self.run_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, payload=None):
        async def _engine(*_a, **_kw):
            return {"steps": [{"name": "bookUrl", "verdict": "pass",
                               "url": "http://x/d",
                               "structured": {"name": "甲书"}}],
                    "pages": []}

        with mock.patch("core.repair.suggest.suggest", _patch_suggest()), \
             mock.patch("core.rule_try.rule_try", _patch_try()), \
             mock.patch("backend.jobs.stage_pipeline._debug_once", side_effect=_engine), \
             mock.patch("backend.jobs.stage_pipeline.probe_render",
                        new=mock.AsyncMock(return_value=None)):
            return asyncio.run(stage_assistant_job.run_stage_assistant_job(
                "job1", _store(),
                payload or {"debug_job_id": "dbg1", "stage": "bookUrl",
                            "fields": ["author"], "source": dict(SOURCE)}))

    def _events(self):
        raw = (self.run_dir / "events.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    def _llm(self):
        raw = (self.run_dir / "llm.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    def test_process_events_are_written_per_field(self):
        """逐字段过程落事件账本：界面吃流才有真进度（不是「响应回来才知道」）。"""
        self._run()
        pairs = [(e.get("entity"), e.get("to")) for e in self._events()]
        self.assertIn(("ai_call", "running"), pairs)
        self.assertIn(("candidate", "accepted"), pairs)
        accepted = [e for e in self._events()
                    if e.get("entity") == "candidate" and e.get("to") == "accepted"]
        self.assertTrue(all(e.get("field") and e.get("data", {}).get("rule") for e in accepted),
                        "每一条落地都要带字段与规则——界面靠它逐行写进输入框")

    def test_llm_ledger_keeps_input_and_output(self):
        """模型调用的**输入输出原文**进 llm.jsonl：摘要列表不带全文，按 seq 单取。"""
        out = self._run()
        records = self._llm()
        self.assertTrue(records)
        first = records[0]
        self.assertIn("PROMPT-", first["prompt"])
        self.assertEqual(first["response"], "{\"fields\":[]}")
        self.assertEqual(first["usage"]["prompt_tokens"], 7)
        self.assertTrue(first["fields"], "这一次调用要问的字段")
        summary = stage_assistant_job.llm_calls(self.run_dir)
        self.assertEqual(len(summary["items"]), len(records))
        self.assertNotIn("prompt", summary["items"][0], "列表不背全文")
        self.assertIn("PROMPT-", stage_assistant_job.llm_call(self.run_dir, 1)["prompt"])
        self.assertIsNone(stage_assistant_job.llm_call(self.run_dir, 99))
        # 任务结果体仍是前端写入用的形状（不带提示词那种大对象）
        self.assertIn("fields", out)
        self.assertIn("budget", out)
        self.assertTrue(out["ok"])
        self.assertEqual(out["stage"], "bookUrl")
        self.assertIn("source", out)
        self.assertIn("changes", out)
        assistant = [(e.get("to"), (e.get("data") or {}).get("code"))
                     for e in self._events() if e.get("entity") == "assistant"]
        self.assertIn(("running", "starting"), assistant)
        self.assertIn("done", [to for to, _code in assistant])

    def test_failure_reason_is_recorded_not_swallowed(self):
        """模型没配：原因原样进事件与预算（AGENTS #4），任务不装成功。"""
        async def fake_off(_ctx):
            return {"llm": "off", "fields": {}, "error": "没有可用的模型"}

        # `rule_try` 也要打桩（同 `_run`）：**免费段那次「引擎真跑」**会走
        # `core.rule_try` → `ensure()` —— 机器上没有热着的 daemon 时它会**真起一个**
        # （28s + 三个 JVM ≈1.2GB，实测；有热 daemon 时又变成复用，结论随机器而变）。
        async def _engine(*_a, **_kw):
            return {"steps": [{"name": "bookUrl", "verdict": "pass",
                               "url": "http://x/d", "structured": {}}], "pages": []}

        with mock.patch("core.repair.suggest.suggest", fake_off), \
             mock.patch("core.rule_try.rule_try", _patch_try()), \
             mock.patch("backend.jobs.stage_pipeline._debug_once", side_effect=_engine), \
             mock.patch("backend.jobs.stage_pipeline.probe_render",
                        new=mock.AsyncMock(return_value=None)):
            out = asyncio.run(stage_assistant_job.run_stage_assistant_job(
                "job1", _store(),
                {"debug_job_id": "dbg1", "stage": "bookUrl", "fields": ["author"],
                 "source": dict(SOURCE)}))
        self.assertIn("没有可用的模型", out["budget"]["model_stop"])
        stopped = [e for e in self._events()
                   if e.get("entity") == "ai_call" and e.get("to") == "failed"]
        self.assertTrue(stopped, "整段停了要说得出为什么")


class NoMaterialWebviewFixTests(unittest.TestCase):
    """没页面材料 + `steps[].fixable` 命中白名单：AI 补全先做**确定性修复**。

    钉的是 2026-10-30 发发漫画那趟：站点 WAF 重置引擎的 TLS 握手，搜索段连页面都没有，
    「AI 补全」原本只剩一句「这一步没有页面材料」。修复=加渲染声明并整链复核（与生成链
    同一件），**复核不过不落改动、全程不调模型**；没有 `fixable` 键的旧任务维持原报错。
    """

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.run_dir = self.tmp / "fix-job1"
        patcher = mock.patch.object(stage_assistant_job, "run_dir_of",
                                    lambda _job_id: self.run_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _store(self, step_row):
        return job_store(steps=[step_row], pages=[])

    def _events(self):
        if not (self.run_dir / "events.jsonl").exists():
            return []
        raw = (self.run_dir / "events.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    def test_fixable_failure_lands_webview_without_model(self):
        st = self._store({"name": "search", "page_id": "", "url": "",
                          "verdict": "fail", "fixable": True})
        patched = {"bookSourceUrl": "https://x",
                   "searchUrl": 'https://x/s?q=k,{"webView":true}'}
        suggest_calls = []

        async def no_model(ctx):
            suggest_calls.append(ctx)
            return {"llm": "ok", "fields": {}}

        def fake_apply(source, step, **kw):
            self.assertEqual(step, "search")
            self.assertEqual(source.get("bookSourceUrl"), "https://x")
            self.assertEqual(source.get("searchUrl"), "https://x/s?q=k")
            self.assertIn("User-Agent", json.loads(source.get("header") or "{}"),
                          "修复用当前草稿（源壳补默认 header），不再回读旧源")
            self.assertEqual(kw.get("keyword"), "我",
                             "复核关键词要一路走到 _verify_inputs（单步调试没有别的来源）")
            return WebViewOutcome(
                status="applied", changed=True, path="searchUrl",
                before="https://x/s?q=k", after=patched["searchUrl"], shape="literal",
                source=patched)

        with mock.patch("core.repair.suggest.suggest", no_model), \
             mock.patch.object(stage_assistant_job, "_land_webview", fake_apply):
            out = asyncio.run(stage_assistant_job.run_stage_assistant_job(
                "job1", st, {"debug_job_id": "dbg1", "stage": "search",
                             "fields": [], "keyword": "我",
                             "source": {"bookSourceUrl": "https://x",
                                        "searchUrl": "https://x/s?q=k"}}))
        self.assertTrue(out["ok"])
        self.assertTrue(out.get("fixed"))
        self.assertEqual(out["fields"], [])
        self.assertEqual(out["source"], patched)
        self.assertEqual(suggest_calls, [], "修复是确定改动，不许花模型调用")
        pairs = [(e.get("entity"), e.get("to")) for e in self._events()]
        self.assertIn(("material", "webview_applied"), pairs)
        self.assertNotIn(("ai_call", "running"), pairs, "没进补全环就不该有补全的开场事件")

    def test_old_task_without_fixable_key_keeps_the_gate(self):
        """旧任务结果没有 `fixable` 键 = 不可修：维持共件那句「没有页面材料」。"""
        from fastapi import HTTPException

        st = self._store({"name": "search", "page_id": "", "url": "", "verdict": "fail"})

        def boom(*_a, **_k):
            raise AssertionError("不可修不该落任何改动")

        with mock.patch.object(stage_assistant_job, "_land_webview", boom):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(stage_assistant_job.run_stage_assistant_job(
                    "job1", st,
                    {"debug_job_id": "dbg1", "stage": "search", "fields": [],
                     "source": {"bookSourceUrl": "https://x"}}))
        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn("没有页面材料", str(raised.exception.detail))


class HandlerRegistrationTests(unittest.TestCase):
    """`kind="stage_assistant"` 必须注册的是**那个协程**，不是别人。

    这条是补的，因为踩过：把辅助函数插到 `@runner.register(...)` 和真正的 job 之间，
    装饰器就落到了辅助函数上——任务一跑 `await HANDLERS[kind](...)`，拿到的是
    辅助函数的**返回值**（一个 str），报 `'str' object can't be awaited`。
    而当时所有用例都直接调 `run_stage_assistant_job`，**绕过了 HANDLERS**，所以全绿。
    """

    def test_handler_is_the_async_job(self):
        import inspect

        from backend.jobs import runner
        from backend.jobs import stage_assistant_job

        handler = runner.HANDLERS.get("stage_assistant")
        self.assertIs(handler, stage_assistant_job.run_stage_assistant_job,
                      "HANDLERS['stage_assistant'] 不是那个 job 函数——装饰器被别的函数拿走了")
        self.assertTrue(inspect.iscoroutinefunction(handler),
                        "job 必须是协程函数，否则 `await HANDLERS[kind](...)` 会失败")


class RejectedFeedbackTests(unittest.TestCase):
    """P4：反馈从上一轮结果体 attempts 重建（不解析事件账本）。"""

    def _prev_store(self, kind="stage_assistant", *, debug="dbg1", stage="bookUrl", attempts=None):
        result = json.dumps({"debug_job_id": debug, "stage": stage, "attempts": attempts or {}})

        class _St:
            def get_job(self, _job_id):
                return {"kind": kind, "result_json": result}

        return _St()

    def test_evidence_from_attempts_and_same_source_guard(self):
        """按字段/失败/去重取证据；不同源的上一轮不采用。"""
        attempts = {
            "name": {"tried": [
                {"rule": "class.nav@text", "ok": False, "count": 0},
                {"rule": "class.title@text", "ok": True, "count": 1},
            ], "observed": "取到 0 条"},
            "author": {"tried": [{"rule": "class.x@text", "ok": False, "count": 0}]},
        }
        out, note = stage_assistant_job._rejected_from_prev_job(
            "prev", ["name"], self._prev_store(attempts=attempts),
            debug_job_id="dbg1", stage="bookUrl")
        self.assertEqual(out, [{"rule": "class.nav@text", "count": 0, "samples": ["取到 0 条"]}])
        self.assertEqual(note, "")
        # 同源守卫：结果体自带的 debug_job_id/step 与本次不一致 → 不采用
        same = {"name": {"tried": [{"rule": "class.nav@text", "ok": False, "count": 0}]}}
        out, note = stage_assistant_job._rejected_from_prev_job(
            "prev", ["name"], self._prev_store(stage="search", attempts=same),
            debug_job_id="dbg1", stage="bookUrl")
        self.assertEqual((out, note), ([], "wrong_source"))

    def test_feedback_missing_reports_reason_code(self):
        """不是补全任务 / 首轮 / 没尝试记录：空 + 原因码，不静默重放。"""
        self.assertEqual(stage_assistant_job._rejected_from_prev_job(
            "prev", ["name"], self._prev_store(kind="jvm_debug"),
            debug_job_id="dbg1", stage="bookUrl"), ([], "not_stage_assistant"))
        self.assertEqual(stage_assistant_job._rejected_from_prev_job(
            "", ["name"], self._prev_store(), debug_job_id="dbg1", stage="bookUrl"), ([], ""))
        self.assertEqual(stage_assistant_job._rejected_from_prev_job(
            "prev", ["name"], self._prev_store(attempts={}),
            debug_job_id="dbg1", stage="bookUrl"), ([], "no_attempts"))


class AttemptsRecordTests(unittest.TestCase):
    """P3：失败字段的「试过什么 + 终态」进结果体的 attempts，供下一步消费。"""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.run_dir = self.tmp / "agent-job1"
        patcher = mock.patch.object(stage_assistant_job, "run_dir_of", lambda _id: self.run_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_failed_field_records_tried_and_terminal(self):
        async def fake(ctx):
            return {"llm": "ok",
                    "fields": {f["field"]: [{"rule": "class.x@text", "why": ""}]
                               for f in ctx.get("fields") or []},
                    "prompt": "p", "response": "{}", "usage": {}}

        with mock.patch("core.repair.suggest.suggest", fake), \
             mock.patch("core.rule_try.rule_try",
                        fake_rule_try([{"ok": False, "values": [], "count": 0, "error": ""}])), \
             mock.patch("core.agent_loop._candidates_for_ai", return_value=[]), \
             mock.patch("backend.jobs.stage_pipeline.probe_render",
                        new=mock.AsyncMock(return_value=None)):
            out = asyncio.run(stage_assistant_job.run_stage_assistant_job(
                "job1", _store(),
                {"debug_job_id": "dbg1", "stage": "bookUrl", "fields": ["author"],
                 "source": dict(SOURCE)}))
        a = out["attempts"]["author"]
        self.assertTrue(a["tried"], "失败的候选要留在尝试记录里")
        self.assertEqual(a["tried"][0]["rule"], "class.x@text")
        self.assertFalse(a["tried"][0]["ok"])
        self.assertEqual(a["terminal"], "no_candidate")


class ScriptErrorRepairTests(unittest.TestCase):
    """规则脚本报错走同一个阶段助手：按异常改脚本，再由引擎复跑验收。"""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.run_dir = self.tmp / "script-job"
        patcher = mock.patch.object(stage_assistant_job, "run_dir_of",
                                    lambda _job_id: self.run_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _store(self):
        source = {
            "bookSourceUrl": "https://example.com",
            "searchUrl": "<js> eval(String(Reload('https://cdn/search.js'))) </js>",
            "ruleSearch": {"bookList": "class.item"},
        }
        return job_store(
            source=source,
            steps=[{"name": "search", "verdict": "fail", "page_id": "search",
                    "url": "",
                    "detail": 'com.script.ScriptException: ReferenceError: "put" is not defined'}],
            pages=[])

    def test_script_error_repairs_rule_script_and_verifies_by_engine(self):
        class FakeClient:
            enabled = True

            class config:
                model = "fake"

            last_usage = {"prompt_tokens": 12}

            async def chat(self, system, user, **_kw):
                self.prompt = user
                return '{"fields": {"searchUrl": "https://example.com/s?q={{key}}"}}'

        client = FakeClient()
        with mock.patch("core.repair.llm.LLMClient", return_value=client),              mock.patch("backend.jobs.stage_pipeline._debug_once",
                        new=mock.AsyncMock(return_value={"steps": [], "pages": []})),              mock.patch("backend.jobs.plan_facts.step_stage_usable",
                        return_value=(True, "")):
            out = asyncio.run(stage_assistant_job.run_stage_assistant_job(
                "job-script", self._store(),
                {"debug_job_id": "dbg1", "stage": "search", "keyword": "我",
                 "source": {"bookSourceUrl": "https://example.com",
                            "searchUrl": "<js> eval(String(Reload('https://cdn/search.js'))) </js>",
                            "ruleSearch": {"bookList": "class.item"}}}))
        self.assertTrue(out["ok"])
        self.assertIn("ReferenceError", client.prompt)
        self.assertIn("searchUrl", client.prompt)
        self.assertEqual(out["source"]["searchUrl"], "https://example.com/s?q={{key}}")
        self.assertIn("searchUrl", [c["path"] for c in out["changes"]])
        self.assertEqual(out["fields"][0]["state"], "verified")
        ledger = stage_assistant_job.llm_calls(self.run_dir)
        self.assertEqual(ledger["items"][0]["kind"], "script_repair")

    def test_script_repair_not_applied_when_engine_recheck_fails(self):
        class FakeClient:
            enabled = True

            class config:
                model = "fake"

            last_usage = {}

            async def chat(self, system, user, **_kw):
                return '{"fields": {"searchUrl": "https://bad.example/search"}}'

        with mock.patch("core.repair.llm.LLMClient", return_value=FakeClient()),              mock.patch("backend.jobs.stage_pipeline._debug_once",
                        new=mock.AsyncMock(return_value={"steps": [], "pages": []})),              mock.patch("backend.jobs.plan_facts.step_stage_usable",
                        return_value=(False, "搜索段仍然没有解析完成")):
            out = asyncio.run(stage_assistant_job.run_stage_assistant_job(
                "job-script2", self._store(),
                {"debug_job_id": "dbg1", "stage": "search", "keyword": "我",
                 "source": {"bookSourceUrl": "https://example.com",
                            "searchUrl": "<js> eval(String(Reload('https://cdn/search.js'))) </js>",
                            "ruleSearch": {"bookList": "class.item"}}}))
        self.assertFalse(out["ok"])
        self.assertIn("未通过引擎复跑", out["reason"])
        self.assertNotIn("source", out)



if __name__ == "__main__":
    unittest.main()
