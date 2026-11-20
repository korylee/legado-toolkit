# -*- coding: utf-8 -*-
"""一键生成任务（``kind="generate_source"``）的开跑前置：**先把引擎准备好**。

钉住一条判据：**准备失败就停在这里，并保留 `prepare` 的原文**。不这么做的话，
坏引擎会让四段各失败一次，最后只剩一句笼统的错——而那个退化不会报错，只是原因变糊
（AGENTS #4）。它只在引擎真起不来时出现，手工很难复现，所以值得一条。

（「预热排在四段之前」不测：顺序由代码位置决定，断言它等于把实现抄进测试。）

引擎是假件：本用例不拉起任何进程、不联网。
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from backend.jobs import generate_source_job as gen
from backend.jobs import stage_pipeline

SOURCE = {
    "bookSourceUrl": "https://example.com", "bookSourceName": "t", "bookSourceType": 2,
    "bookSourceGroup": "", "enabled": True, "searchUrl": "",
    "ruleSearch": {}, "ruleBookInfo": {}, "ruleToc": {}, "ruleContent": {},
}


def _no_stages():
    """四段**一条都不许跑**：这里是单元测试，联网调模型会把它变成集成测试（实测 80 秒）。

    对「预热失败」那个用例它同时是判据本身——准备失败还往下跑，就会撞上这个断言。
    """
    return mock.patch.object(gen, "_fill_stage",
                             side_effect=AssertionError("预热失败不该跑四段"))


class _Store:
    """`run_generate_job` 只向任务行问一次详情，这里给空——它自己会走兜底分支。"""

    def get_job(self, job_id):
        return None


def _run(job_id: str, prepare_result: dict):
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = pathlib.Path(tmp) / "run"
        run_dir.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(gen, "run_dir_of", return_value=run_dir), \
             mock.patch.object(gen.runner, "update_phase"), \
             mock.patch.object(gen.runner, "update_stage"), \
             mock.patch("core.jvm_daemon.prepare", return_value=prepare_result),              _no_stages():
            out = asyncio.run(gen.run_generate_job(job_id, _Store(), {
                "url": "https://example.com/s?q=x", "keyword": "x",
                "source": dict(SOURCE), "timeout": 5,
            }))
        events = [json.loads(line) for line in
                  (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
                  if line.strip()]
    return out, events


class EnginePrepareTests(unittest.TestCase):
    def test_prepare_failure_stops_with_the_original_reason(self):
        out, events = _run("warm-fail", {"outcome": "failed", "reason": "gradle 挂了"})
        pairs = [(e.get("entity"), e.get("to")) for e in events]
        self.assertEqual(pairs[:2], [("job", "running"), ("engine", "preparing")])
        # 不带着坏引擎跑四段：一条 stage_* 都不该出现
        self.assertFalse([e for e in events if e.get("entity") == "stage"])
        self.assertIn("gradle 挂了", out["stop_reason"])
        self.assertEqual(out["stages"], [])
        # 终态事件仍要写（界面靠它收尾）
        self.assertEqual((events[-1].get("entity"), events[-1].get("to")),
                         ("job", "failed"))


class GenerateFailureTests(unittest.TestCase):
    def test_debug_error_without_material_preserves_engine_reason(self):
        result = {"steps": [{"name": "search", "verdict": "fail",
                             "detail": "java.net.ConnectException: proxy refused"}], "pages": []}
        with mock.patch.object(stage_pipeline, "_debug_once", new=mock.AsyncMock(return_value=result)):
            with self.assertRaisesRegex(RuntimeError, "proxy refused"):
                asyncio.run(gen._fill_stage(SOURCE, "x", "search", 5, "j", pathlib.Path('.')))

    def test_fill_failure_reason_reaches_result(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(gen, "run_dir_of", return_value=pathlib.Path(tmp)), \
             mock.patch.object(gen.runner, "update_phase"), \
             mock.patch.object(gen.runner, "update_stage"), \
             mock.patch.object(gen, "_prepare_engine", new=mock.AsyncMock(return_value={"outcome": "ready"})), \
             mock.patch.object(gen, "_fill_stage", new=mock.AsyncMock(
                 return_value=gen.StageFill({}, [], "缺少目标材料"))):
            out = asyncio.run(gen.run_generate_job("reason", _Store(), {
                "url": "https://example.com/s?q=x", "keyword": "x", "source": dict(SOURCE)}))
        self.assertFalse(out["passed"])
        self.assertEqual(out["stop_reason"], "缺少目标材料")

class AbsUrlTests(unittest.TestCase):
    """给 App 的调试 key 用：补绝对、**保留** `,{json}` 选项（不能用会剥选项的 rule_url）。"""

    def test_keeps_options_and_absolutizes(self):
        self.assertEqual(
            gen._abs_url('/ch/1.html,{"webView":true}', "https://a.com/book/1"),
            'https://a.com/ch/1.html,{"webView":true}')
        self.assertEqual(gen._abs_url("/ch/1.html", "https://a.com/book/1"),
                         "https://a.com/ch/1.html")
        self.assertEqual(gen._abs_url("", "https://a.com"), "")


class ContentShapeGenerationTests(unittest.TestCase):
    """编码类正文命中已知形态时，**不花模型调用**直接生成规则。

    证据：qwmh（base64+分隔符）确定性生成后引擎 pass、判据 pass；同页模型自由写要 172s。
    """

    def _fill(self, html, pick=None):
        debug = {"steps": [{"name": "content", "page_id": "p", "verdict": "pass"}],
                 "pages": [{"id": "p", "html": html, "page_layer": {}}]}
        material = (html, "https://x/1.html", debug, "static_html", {}, {})
        picker = (mock.AsyncMock(side_effect=pick) if pick is not None
                  else mock.AsyncMock(side_effect=AssertionError("单条候选不该裁决")))
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "run"
            run_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(stage_pipeline, "_debug_once", return_value=debug), \
                 mock.patch.object(stage_pipeline, "segment_usable", return_value=(True, "")), \
                 mock.patch("core.repair.arbiter.pick_content", picker), \
                 mock.patch("backend.jobs.debug_materials.debug_step_material",
                            return_value=material), \
                 mock.patch("core.repair.llm.LLMClient.chat",
                            side_effect=AssertionError("形态可判定时不该调模型")):
                return asyncio.run(gen._fill_stage(
                    dict(SOURCE), "--https://x/1.html", "content", 5, "j", run_dir))

    def test_multiple_dom_candidates_are_arbitrated(self):
        """两条都过硬约束时，用 agent 给的下标选（这里选第二条 reader）。"""
        html = ('<div class="gift"><img src="https://a/1.png"><img src="https://a/2.png"></div>'
                '<div class="reader"><img data-original="https://b/1.jpg">'
                '<img data-original="https://b/2.jpg"></div>')

        async def pick(options):
            # 不绑定候选顺序：结构评分应把 reader 排前面，裁决只按语义选。
            return next(i for i, opt in enumerate(options)
                        if "reader" in opt.get("selector", ""))

        fill = self._fill(html, pick=pick)
        rows = fill.rows
        self.assertEqual(rows[0]["field"], "content")
        self.assertIn("reader", rows[0]["rule"])

    def test_b64_shape_generates_without_model(self):
        import base64

        urls = ["https://img.example.com/%d.jpg" % i for i in range(12)]
        b64 = base64.b64encode("$sep$".join(urls).encode()).decode()
        fill = self._fill(
            '<script>var payload = "%s";</script>' % b64)
        rows = fill.rows
        self.assertEqual([r["field"] for r in rows], ["content"])
        self.assertIn("java.base64Decode", rows[0]["rule"])

    def test_dom_container_generates_html_rule(self):
        """DOM 正文：容器选择器 + `@html`，同样零模型调用。"""
        html = ('<div class="reader-pages"><img src="https://a/1.jpg">'
                '<img src="https://a/2.jpg"><img src="https://a/3.jpg"></div>')
        fill = self._fill(html)
        rows = fill.rows
        self.assertEqual([r["field"] for r in rows], ["content"])
        self.assertEqual(rows[0]["rule"], "div.reader-pages@html")


class ProxyRetryTests(unittest.IsolatedAsyncioTestCase):
    """直连失败写在 `step.detail` 里时也要切代理重试（实测 2026-11-08 包子）。"""

    async def test_step_level_transport_failure_retries_with_proxy(self):
        calls = []

        def fake_debug(source, key, timeout=None, keep_run_dir=False, job_id="", proxy=""):
            calls.append(proxy)
            if len(calls) == 1:
                return {"steps": [{"name": "bookUrl", "verdict": "fail",
                                   "detail": "java.net.SocketTimeoutException: Connect timed out"}],
                        "pages": []}
            return {"steps": [{"name": "bookUrl", "verdict": "pass"}], "pages": []}

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp)
            with mock.patch("core.jvm_debug.run_jvm_debug", fake_debug), \
                    mock.patch("backend.jobs.debug_materials.engine_proxy",
                               lambda **kw: ""), \
                    mock.patch("core.settings_store.resolve_proxy",
                               lambda: "http://127.0.0.1:7890"), \
                    mock.patch("core.proxy_policy.proxy_reachable", lambda p: True):
                out = await gen._debug_once(SOURCE, "https://example.com", "bookUrl",
                                            5, "t", run_dir)
            events = [json.loads(line) for line in
                      (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
                      if line.strip()]
        self.assertEqual(calls, ["", "http://127.0.0.1:7890"])
        self.assertEqual(out["steps"][0]["verdict"], "pass")
        self.assertTrue(any(e.get("entity") == "stage" and e.get("to") == "debug_retry"
                            for e in events))


class ListArbiterFillTests(unittest.TestCase):
    """search/toc：多条候选过硬约束时由 agent 选；单条不调裁决。"""

    HTML = ('<div class="nav"><a href="/custom/1">作品要求</a>'
            '<a href="/custom/2">漫画签约</a></div>'
            '<div class="list">'
            + "".join('<div class="card"><a href="/comic/%d">书%d</a></div>' % (i, i)
                      for i in range(3))
            + '</div>')

    def _fill(self, html, pick, probe_name="绍宋"):
        material = (html, "https://x/search?q=绍宋", {"steps": [], "pages": []},
                    "static_html", {}, {})
        probe = {"steps": [{"name": "search", "verdict": "pass",
                            "structured": {"items": [{"name": probe_name,
                                                      "book_url": "/comic/1"}]}}],
                 "pages": []}
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp)
            with mock.patch.object(stage_pipeline, "_debug_once", return_value=probe), \
                 mock.patch.object(stage_pipeline, "segment_usable", return_value=(True, "")), \
                 mock.patch("core.repair.arbiter.pick_entries",
                            mock.AsyncMock(side_effect=pick)), \
                 mock.patch("core.repair.llm.LLMClient.chat",
                            side_effect=AssertionError("不该调模型")), \
                 mock.patch("backend.jobs.debug_materials.debug_step_material",
                            return_value=material):
                return asyncio.run(gen._fill_stage(dict(SOURCE), "绍宋", "search",
                                                   5, "j", run_dir))

    def test_arbiter_picks_list(self):
        async def pick(stage, options, context):
            return 0

        fill = self._fill(self.HTML, pick)
        rows = fill.rows
        self.assertEqual(rows[0]["field"], "book_list")
        self.assertEqual(rows[0]["rule"], "div.list > div")

    def test_single_candidate_skips_arbiter(self):
        async def boom(*a, **k):
            raise AssertionError("单条候选不该裁决")

        html = ('<div class="list">'
                + "".join('<div class="card"><a href="/comic/%d">书%d</a></div>' % (i, i)
                          for i in range(3)) + '</div>')
        fill = self._fill(html, boom)
        rows = fill.rows
        self.assertEqual(rows[0]["rule"], "div.list > div")

    def test_weak_single_candidate_falls_back_to_model(self):
        """单候选但书名不含搜索词（证据弱）：不落源，转模型。"""
        async def boom(*a, **k):
            raise AssertionError("单条候选不该裁决")

        html = ('<div class="list">'
                + "".join('<div class="card"><a href="/comic/%d">作品要求</a></div>' % i
                          for i in range(3)) + '</div>')
        fill = self._fill(html, boom, probe_name="作品要求")
        rows, reason, verified = fill.rows, fill.reason, fill.verified
        self.assertEqual(rows, [])
        self.assertFalse(verified)


class StageFailureTests(unittest.TestCase):
    """「未验」与「验不过」要分开说。"""

    def test_pending_rows_are_unverified(self):
        rows = [{"field": "book_list", "rule": ".list", "pending_engine": True,
                 "fail_code": "rule_try_budget"}]
        reason, unverified, codes = gen._stage_failure(rows, "预算用尽")
        self.assertTrue(unverified)
        self.assertIn("未验证", reason)
        self.assertEqual(codes, ["rule_try_budget"])

    def test_engine_failed_rows_are_not_unverified(self):
        rows = [{"field": "book_list", "rule": ".list"}]
        reason, unverified, _codes = gen._stage_failure(rows, "取到 0 条")
        self.assertFalse(unverified)
        self.assertIn("验不过", reason)


class WeakListEvidenceTests(unittest.TestCase):
    def test_toc_unrelated_is_weak(self):
        self.assertTrue(gen._weak_list_evidence("toc", {"items": 10, "same_book": 0.0}))
        self.assertFalse(gen._weak_list_evidence("toc", {"items": 10, "same_book": 0.9}))

    def test_search_unrelated_is_weak(self):
        self.assertTrue(gen._weak_list_evidence("search", {"items": 4, "keyword_hits": 0.0}))
        self.assertFalse(gen._weak_list_evidence("search", {"items": 1, "keyword_hits": 1.0}))


if __name__ == "__main__":
    unittest.main()
