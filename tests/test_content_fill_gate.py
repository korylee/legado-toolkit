# -*- coding: utf-8 -*-
"""正文补全的引擎闸：坏形状（JSON / 占位）判失败，不派生、不落源。

钉住 P2 的两处接线：verify_content_rows 与 _derive_content_for_webjs 都复用
_probe_candidate → segment_usable → judge_content，模型产出的正文不再只看 rule_try 的 count。
"""
import asyncio
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from backend.jobs import stage_pipeline
from core import request_context
from core.fetch import merge_header_text

SOURCE = {"bookSourceUrl": "https://example.com", "bookSourceType": 2, "ruleContent": {}}


def _all403(url, headers, timeout):
    return 403, "text/html", 0


def _referer(url, headers, timeout):
    return (200, "image/webp", 2048) if "Referer" in headers else (403, "text/html", 0)


def _stage(**kw):
    base = dict(source=dict(SOURCE), url="https://example.com/chapter/1", stage="content",
                timeout=5, job_id="j", run_dir=None, rejected=None, result={}, result2={},
                html="{}", base_url="https://example.com", kind="json_body",
                structured={}, runtime={}, facts={}, page_stats=None)
    base.update(kw)
    return stage_pipeline.StageMaterial(**base)


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))


class VerifyContentRowsTests(_TmpCase):
    def test_bad_shape_marks_content_failed(self):
        """JSON / 占位这类形状：engine 闸判失败 → 清规则、标 content_shape，不当成功。"""
        st = _stage(run_dir=pathlib.Path(self.tmp))
        rows = [{"field": "content", "rule": "@js:result", "why": ""}]
        bad = mock.AsyncMock(return_value=({}, False, "正文里没有解析出任何图片地址"))
        with mock.patch.object(stage_pipeline, "_probe_candidate", new=bad):
            out, outcome = asyncio.run(stage_pipeline.verify_content_step(st, rows))
        self.assertEqual(outcome["status"], "failed")
        self.assertIn("没有解析出", outcome["why"])
        self.assertEqual(out[0]["rule"], "")
        self.assertTrue(out[0].get("ai_failed"))
        self.assertEqual(out[0]["fail_code"], "content_shape")


    def _content_out(self):
        return {"steps": [{"name": "content", "structured": {
            "content": '<img src="https://two.mhpic.net/x.webp">'}}]}

    def test_image_probe_unverifiable_keeps_rule(self):
        """引擎过但图片全 403：判 unverifiable，保留规则、不判坏。"""
        st = _stage(run_dir=pathlib.Path(self.tmp), facts={"image_fetch": _all403})
        rows = [{"field": "content", "rule": "@js:result", "why": ""}]
        okmock = mock.AsyncMock(return_value=(self._content_out(), True, ""))
        with mock.patch.object(stage_pipeline, "_probe_candidate", new=okmock):
            out, outcome = asyncio.run(stage_pipeline.verify_content_step(st, rows))
        self.assertEqual(outcome["status"], "unverifiable")
        self.assertFalse(out[0].get("pending_engine"))
        self.assertFalse(out[0].get("ai_failed"))

    def test_image_probe_usable_reports_header(self):
        """引擎过且带 Referer 能 200：usable，带回必需请求头。"""
        st = _stage(run_dir=pathlib.Path(self.tmp), facts={"image_fetch": _referer},
                   base_url="https://example.com/chapter/1")
        rows = [{"field": "content", "rule": "@js:result", "why": ""}]
        okmock = mock.AsyncMock(return_value=(self._content_out(), True, ""))
        with mock.patch.object(stage_pipeline, "_probe_candidate", new=okmock):
            _out, outcome = asyncio.run(stage_pipeline.verify_content_step(st, rows))
        self.assertEqual(outcome["status"], "usable")
        self.assertEqual(outcome["required_header"].get("Referer"),
                         "https://example.com/")



    def test_content_outcome_for_generation(self):
        """生成链复用同一图片探测结论（不跑引擎）。"""
        st = _stage(run_dir=pathlib.Path(self.tmp), facts={"image_fetch": _referer},
                   base_url="https://example.com/chapter/1")
        out = self._content_out()
        outcome = stage_pipeline.content_outcome_for(
            st.source, "https://example.com/chapter/1", "content", out, {"image_fetch": _referer})
        self.assertEqual(outcome["status"], "usable")
        self.assertEqual(outcome["required_header"].get("Referer"),
                         "https://example.com/")


    def test_merge_header_text_keeps_existing(self):
        text, why = merge_header_text('{"User-Agent":"UA"}', {"Referer": "https://x/"})
        self.assertEqual(why, "")
        import json
        self.assertEqual(json.loads(text),
                         {"User-Agent": "UA", "Referer": "https://x/"})
        self.assertIn("JS", merge_header_text("@js:return {}", {"Referer": "x"})[1])

    def test_webview_source_forces_probe_webview(self):
        """源里这一步规则带 webView：探针必须带同样选项（否则 JSON 规则会在 HTML 上假通过）。"""
        src = dict(SOURCE, ruleToc={"chapterUrl": '@href##$##,{"webView":true}'})
        st = _stage(run_dir=pathlib.Path(self.tmp), kind="json_body", source=src)
        self.assertTrue(request_context.rule_has_webview(st.source, st.stage))
        url, why = stage_pipeline._content_probe_url(st, False)
        self.assertEqual(why, "")
        self.assertIn("webView", url)


class DeriveContentGateTests(_TmpCase):
    def test_json_output_is_not_derived(self):
        """webJs 产出 JSON 文本时（judge 判失败）：不派生 content，webJs 判失败。"""
        st = _stage(run_dir=pathlib.Path(self.tmp), rendered=True)
        rows = [{"field": "webJs", "rule": "result = JSON.stringify(params)"}]
        out = {"steps": [{"name": "content", "structured": {
            "content": json.dumps({"chapter_images": ["https://x/a.jpg"]})}}]}
        bad = mock.AsyncMock(return_value=(out, False, "正文里没有解析出任何图片地址"))
        with mock.patch.object(stage_pipeline, "_probe_candidate", new=bad):
            rows2, ok = asyncio.run(stage_pipeline._derive_content_for_webjs(st, rows))
        self.assertFalse(ok)
        self.assertEqual(rows2[0]["rule"], "")
        self.assertTrue(rows2[0].get("ai_failed"))
        self.assertFalse(any(r.get("field") == "content" for r in rows2),
                         "JSON 输出不该派生 content")


if __name__ == "__main__":
    unittest.main()
