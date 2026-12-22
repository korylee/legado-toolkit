# -*- coding: utf-8 -*-
"""阶段执行共用层（`backend.jobs.stage_runner`）与阶段助手任务（`stage_assistant`）。

钉住三条关键契约：
  - 显式 `wants` 只改所选字段，未选字段保持原值；不填字段时补全本段全部可补字段；
  - 快验 `verified=True` 不算数：每一段都必须由引擎复跑 + 字段验收/`segment_usable` 验收；
  - 阶段助手只以当前草稿源为种子、只对目标段执行，并且只有验收通过才返回源。
"""
from __future__ import annotations

import asyncio
import copy
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException

from backend.jobs import stage_assistant_job, stage_pipeline, stage_runner


def _material(source, url, stage, job_id, run_dir):
    return stage_pipeline.StageMaterial(
        source=source, url=url, stage=stage, timeout=5, job_id=job_id,
        run_dir=run_dir, rejected=None, result={}, result2={}, html="",
        base_url="", kind="", structured={}, runtime={}, facts={}, page_stats={})


def _toc_result():
    return {"steps": [{"name": "toc", "verdict": "pass",
                       "url": "https://example.com/book/1",
                       "structured": {"chapters": [
                           {"chapter_name": "第1话",
                            "chapter_url": "https://example.com/ch/1"}]}}],
            "pages": []}


class StageRunnerTests(unittest.TestCase):

    def test_explicit_fields_only_updates_selected_and_keeps_other_rules(self):
        old_source = {
            "bookSourceUrl": "https://example.com", "bookSourceType": 2,
            "ruleSearch": {"bookList": "old-search"},
            "ruleToc": {
                "chapterList": "old-list",
                "chapterName": "h2@text",
                "chapterUrl": 'a@href##$##,{"webView":true}',
            },
        }
        fill = stage_pipeline.StageFill(
            _toc_result(),
            [{"field": "chapter_list", "rule": "ul.ch > li"},
             {"field": "chapter_name", "rule": "span@text"}],
            verified=True)
        seen = {"read": [], "debug": [], "debug_kw": [], "usable": 0}

        async def _read(source, url, stage, timeout, job_id, run_dir,
                        rejected=None, **kw):
            seen["read"].append(copy.deepcopy(source))
            return _material(source, url, stage, job_id, run_dir)

        async def _plan(_material, **kw):
            return fill

        async def _debug(source, url, stage, timeout, job_id, run_dir, **kw):
            seen["debug"].append(copy.deepcopy(source))
            seen["debug_kw"].append(kw)
            return _toc_result()

        def _usable(stage, *args, **kwargs):
            seen["usable"] += 1
            return True, ""

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "run"
            run_dir.mkdir()
            with mock.patch.object(stage_pipeline, "read_material", side_effect=_read),                  mock.patch.object(stage_pipeline, "plan_stage", side_effect=_plan),                  mock.patch.object(stage_pipeline, "_debug_once", side_effect=_debug),                  mock.patch.object(stage_pipeline, "segment_usable", side_effect=_usable):
                run = asyncio.run(stage_runner.run_stage(
                    old_source, "toc", "https://example.com/book/1",
                    timeout=5, job_id="j1", run_dir=run_dir,
                    cookie="sid=1", proxy="http://p.test",
                    wants=["chapter_list"], retries=1))

        self.assertTrue(run.ok, run.reason)
        # 不再先清整段：读写用的都是原源，未选字段保持原值
        read_source = seen["read"][0]
        self.assertEqual(read_source["ruleToc"]["chapterList"], "old-list")
        self.assertEqual(read_source["ruleToc"]["chapterName"], "h2@text")
        self.assertEqual(read_source["ruleToc"]["chapterUrl"], old_source["ruleToc"]["chapterUrl"])
        self.assertEqual(read_source["ruleSearch"]["bookList"], "old-search")
        # 只写所选字段：模型多给的 chapter_name 被挡掉，旧值不动
        self.assertEqual(run.source["ruleToc"]["chapterList"], "ul.ch > li")
        self.assertEqual(run.source["ruleToc"]["chapterName"], "h2@text")
        self.assertEqual(run.source["ruleToc"]["chapterUrl"], old_source["ruleToc"]["chapterUrl"])
        self.assertEqual(run.source["ruleSearch"]["bookList"], "old-search")
        # 规则落源后确实重跑了引擎并过 segment_usable（verified=True 不跳过）
        self.assertEqual(len(seen["debug"]), 1)
        self.assertEqual(seen["debug"][0]["ruleToc"]["chapterList"], "ul.ch > li")
        self.assertEqual(seen["debug_kw"][0],
                         {"cookie": "sid=1", "proxy": "http://p.test"})
        self.assertEqual(seen["usable"], 1)

    def test_verified_fill_still_needs_engine_acceptance(self):
        fill = stage_pipeline.StageFill(
            {}, [{"field": "book_list", "rule": "ul > li"},
                 {"field": "book_url", "rule": "a@href"},
                 {"field": "name", "rule": "a@text"}],
            verified=True)
        calls = {"debug": 0, "usable": 0}

        async def _read(source, url, stage, timeout, job_id, run_dir,
                        rejected=None, **kw):
            return _material(source, url, stage, job_id, run_dir)

        async def _plan(_material, **kw):
            return fill

        async def _debug(source, url, stage, timeout, job_id, run_dir, **kw):
            calls["debug"] += 1
            return {"steps": [{"name": "search", "verdict": "fail",
                               "detail": "取到 0 条"}], "pages": []}

        def _usable(*args, **kwargs):
            calls["usable"] += 1
            return False, "取到 0 条"

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "run"
            run_dir.mkdir()
            with mock.patch.object(stage_pipeline, "read_material", side_effect=_read), \
                 mock.patch.object(stage_pipeline, "plan_stage", side_effect=_plan), \
                 mock.patch.object(stage_pipeline, "_debug_once", side_effect=_debug), \
                 mock.patch.object(stage_pipeline, "segment_usable", side_effect=_usable):
                run = asyncio.run(stage_runner.run_stage(
                    {"bookSourceUrl": "https://example.com",
                     "searchUrl": "https://example.com/s?q={{key}}",
                     "ruleSearch": {}},
                    "search", "x", timeout=5, job_id="j1", run_dir=run_dir,
                    keyword="x", retries=1))

        self.assertFalse(run.ok)
        self.assertIn("取到 0 条", run.reason)
        self.assertEqual(calls["debug"], 1)
        self.assertEqual(calls["usable"], 1)

    def test_failure_driven_render_probe_replaces_material_once(self):
        """静态材料判不过才探一次渲染，换材料重排；每段最多一次。"""
        rows_static = [{"field": "chapter_list", "rule": "old-sel"}]
        rows_rendered = [{"field": "chapter_list", "rule": "new-sel"}]
        seen = {"plans": [], "probes": 0, "debug": 0}

        async def _read(source, url, stage, timeout, job_id, run_dir,
                        rejected=None, **kw):
            return _material(source, url, stage, job_id, run_dir)

        async def _plan(mat, **kw):
            seen["plans"].append(mat)
            if mat.rendered:
                return stage_pipeline.StageFill(_toc_result(), rows_rendered, "")
            return stage_pipeline.StageFill({}, rows_static, "")

        async def _debug(source, url, stage, timeout, job_id, run_dir, **kw):
            seen["debug"] += 1
            return _toc_result()

        verdicts = iter([(False, "取到 0 条"), (True, "")])

        def _usable(stage, *args, **kwargs):
            return next(verdicts)

        async def _probe(mat, **kw):
            seen["probes"] += 1
            seen["probe_arg"] = mat
            return mat._replace(rendered=True, kind="rendered_dom")

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "run"
            run_dir.mkdir()
            with mock.patch.object(stage_pipeline, "read_material", side_effect=_read), \
                 mock.patch.object(stage_pipeline, "plan_stage", side_effect=_plan), \
                 mock.patch.object(stage_pipeline, "_debug_once", side_effect=_debug), \
                 mock.patch.object(stage_pipeline, "segment_usable", side_effect=_usable), \
                 mock.patch.object(stage_pipeline, "probe_render", side_effect=_probe):
                run = asyncio.run(stage_runner.run_stage(
                    {"bookSourceUrl": "https://example.com", "bookSourceType": 2,
                     "ruleToc": {}},
                    "toc", "https://example.com/book/1", timeout=5,
                    job_id="j1", run_dir=run_dir, retries=1))

        self.assertTrue(run.ok, run.reason)
        self.assertEqual(seen["probes"], 1)
        self.assertFalse(seen["probe_arg"].rendered)
        self.assertTrue(seen["plans"][1].rendered)
        self.assertEqual(run.source["ruleToc"]["chapterList"], "new-sel")
        self.assertEqual(seen["debug"], 2)

    def test_unsettled_render_on_failure_keeps_reason_and_still_probes_once(self):
        """渲染后仍不可用：失败原因带上未稳定诊断，且不出现第二次探测。"""
        seen = {"probes": 0}

        async def _read(source, url, stage, timeout, job_id, run_dir,
                        rejected=None, **kw):
            return _material(source, url, stage, job_id, run_dir)

        async def _plan(mat, **kw):
            rows = [{"field": "chapter_list", "rule": "sel-%s" % mat.rendered}]
            return stage_pipeline.StageFill(_toc_result(), rows, "")

        async def _debug(source, url, stage, timeout, job_id, run_dir, **kw):
            return _toc_result()

        def _usable(*args, **kwargs):
            return False, "没有选中章节"

        async def _probe(mat, **kw):
            seen["probes"] += 1
            return mat._replace(rendered=True, kind="rendered_dom",
                                render_unsettled=True,
                                render_settle_reason="mutation",
                                render_settle_idle_ms=120)

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "run"
            run_dir.mkdir()
            with mock.patch.object(stage_pipeline, "read_material", side_effect=_read), \
                 mock.patch.object(stage_pipeline, "plan_stage", side_effect=_plan), \
                 mock.patch.object(stage_pipeline, "_debug_once", side_effect=_debug), \
                 mock.patch.object(stage_pipeline, "segment_usable", side_effect=_usable), \
                 mock.patch.object(stage_pipeline, "probe_render", side_effect=_probe):
                run = asyncio.run(stage_runner.run_stage(
                    {"bookSourceUrl": "https://example.com", "bookSourceType": 2,
                     "ruleToc": {}},
                    "toc", "https://example.com/book/1", timeout=5,
                    job_id="j1", run_dir=run_dir, retries=2))

        self.assertFalse(run.ok)
        self.assertEqual(seen["probes"], 1)
        self.assertIn("渲染后页面未稳定", run.reason)
        self.assertIn("DOM 还在变化", run.reason)
        self.assertIn("0.1 秒", run.reason)

    def test_toc_webview_verify_uses_toc_step_url_not_detail_url(self):
        """目录段复核 webView 必须用目录步的实际地址，不能被生成链的详情页地址顶替。"""
        from backend.jobs.engine_verify import WebViewOutcome
        fill = stage_pipeline.StageFill(
            _toc_result(),
            [{"field": "chapter_list", "rule": "ul.ch > li"}],
            verified=True, needs_webview=True)

        async def _read(source, url, stage, timeout, job_id, run_dir,
                        rejected=None, **kw):
            return _material(source, url, stage, job_id, run_dir)

        async def _plan(_material, **kw):
            return fill

        async def _debug(source, url, stage, timeout, job_id, run_dir, **kw):
            return _toc_result()

        captured = {}

        def _verify(source, stage, **kw):
            captured.update({"stage": stage, **kw})
            return WebViewOutcome(status="already", changed=False, source=source)

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "run"
            run_dir.mkdir()
            with mock.patch.object(stage_pipeline, "read_material", side_effect=_read),                  mock.patch.object(stage_pipeline, "plan_stage", side_effect=_plan),                  mock.patch.object(stage_pipeline, "_debug_once", side_effect=_debug),                  mock.patch.object(stage_pipeline, "segment_usable", return_value=(True, "")),                  mock.patch("backend.jobs.engine_verify.verify_webview", side_effect=_verify):
                run = asyncio.run(stage_runner.run_stage(
                    {"bookSourceUrl": "https://example.com", "bookSourceType": 0,
                     "ruleToc": {}},
                    "toc", "https://example.com/book/1", timeout=5,
                    job_id="j1", run_dir=run_dir, retries=1,
                    toc_url="https://example.com/detail/1"))
        self.assertTrue(run.ok, run.reason)
        self.assertEqual(captured["stage"], "toc")
        self.assertEqual(captured["toc_url"], "https://example.com/book/1")

    def test_stage_assistant_route_uses_draft_source_and_only_returns_accepted_source(self):
        from backend.api.rules import stage_assistant
        from backend.schemas import StageAssistantRequest

        draft = {
            "bookSourceUrl": "https://example.com", "bookSourceType": 2,
            "ruleToc": {"chapterList": "old-list", "chapterUrl": "old@href"},
        }
        submitted = {}

        def fake_submit(kind, payload=None, **kw):
            submitted.update({"kind": kind, "payload": payload or {}, "kw": kw})
            return "sa-job"

        with mock.patch("backend.api.rules.runner.submit", side_effect=fake_submit):
            out = asyncio.run(stage_assistant(StageAssistantRequest(
                source=draft, stage="toc", debug_job_id="dbg1", timeout=5)))
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(stage_assistant(StageAssistantRequest(
                    source=draft, stage="nope", debug_job_id="dbg1")))
        self.assertEqual(out.get("job_id"), "sa-job")
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(submitted["kind"], "stage_assistant")
        self.assertEqual(submitted["kw"].get("lane"), "jvm")
        payload = submitted["payload"]
        self.assertEqual(payload["source"], draft)
        self.assertEqual(payload["stage"], "toc")
        self.assertNotIn("replace_existing", payload, "字段范围由请求 fields 显式给出")

        result_json = json.dumps({
            "steps": [{"name": "toc", "page_id": "detail", "verdict": "fail",
                       "url": "https://example.com/book/1", "structured": {}}],
            "pages": [{"id": "detail", "url": "https://example.com/book/1",
                       "html": "<html><ul class='ch'><li>1</li></ul></html>",
                       "page_layer": {"layer": "L1"}}],
        })

        class _St:
            def get_job(self, _job_id):
                return {"result_json": result_json,
                        "payload": json.dumps({"cookie": "sid=1",
                                               "proxy": "http://p.test"})}

        calls = []

        async def _run_stage(source, stage, start, **kw):
            calls.append({"source": copy.deepcopy(source), "stage": stage,
                          "start": start, **kw})
            if len(calls) == 1:
                return stage_runner.StageRun(
                    stage=stage, ok=True, reason="",
                    source={**source, "ruleToc": {
                        "chapterList": "ul.ch > li", "chapterUrl": "a@href"}},
                    fields=[{"field": "chapter_list", "rule": "ul.ch > li",
                             "state": "verified"}])
            return stage_runner.StageRun(stage=stage, ok=False,
                                         reason="验不过：没有取到章节")

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = pathlib.Path(tmp) / "sa"
            with mock.patch.object(stage_assistant_job, "run_dir_of",
                                   return_value=run_dir),                  mock.patch.object(stage_assistant_job.stage_runner, "run_stage",
                                   side_effect=_run_stage):
                ok_out = asyncio.run(stage_assistant_job.run_stage_assistant_job(
                    "sa1", _St(), payload))
                bad_out = asyncio.run(stage_assistant_job.run_stage_assistant_job(
                    "sa2", _St(), payload))

        first = calls[0]
        self.assertEqual(first["stage"], "toc")
        self.assertEqual(first["start"], "https://example.com/book/1")
        self.assertEqual(first["source"]["bookSourceUrl"], draft["bookSourceUrl"])
        self.assertEqual(first["source"]["bookSourceType"], 2)
        self.assertEqual(first["source"]["ruleToc"], draft["ruleToc"])
        self.assertIn("User-Agent", json.loads(first["source"]["header"]))
        self.assertEqual(first["cookie"], "sid=1")
        self.assertEqual(first["proxy"], "http://p.test")
        self.assertIsNone(first["wants"], "未传 fields = 补全本段全部可补字段")
        self.assertTrue(first["fill_all"])
        self.assertEqual(first["source"]["ruleToc"], draft["ruleToc"],
                         "不再清空整段旧规则")
        self.assertTrue(ok_out["ok"])
        self.assertEqual(ok_out["stage"], "toc")
        self.assertEqual(ok_out["source"]["ruleToc"]["chapterList"], "ul.ch > li")
        self.assertTrue(any(c["path"] == "ruleToc.chapterList"
                            for c in ok_out["changes"]))
        self.assertFalse(bad_out["ok"])
        self.assertIn("没有取到章节", bad_out["reason"])
        self.assertNotIn("source", bad_out)

if __name__ == "__main__":
    unittest.main()
