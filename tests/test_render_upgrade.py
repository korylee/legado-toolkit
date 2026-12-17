# -*- coding: utf-8 -*-
"""渲染探测：失败驱动的一次 `render_key` 重跑与稳定事实交接。

钉两件事（都是「少了它就静默走回头路」的判据）：

  ① **key 形态**：渲染不是我们另发明的参数，而是把用户在源里会写的那条 URL 选项
     （`,{"webView":true}`）拼上去——上游 `AnalyzeUrl` 按这条语法解析。
  ② **探测的边界**：不再由 `material_verdict` 预判；只在页面存在、未被拦截、有地址、
     尚未渲染时跑，且每段最多一次（失败留原因，不重试）。

不跑 Gradle、不联网：引擎执行体打桩。
"""
from __future__ import annotations

import json
import unittest

from backend.jobs import debug_materials as DM
from core.debug_keys import render_key
from core.jvm_debug import MATERIAL_RENDERED_DOM


def _job(result: dict) -> dict:
    return {"payload": json.dumps({"source": {"bookSourceUrl": "https://x.com"}}),
            "result_json": json.dumps(result)}


def _result(*, layer: str, url: str, html: str = "<html>static</html>") -> dict:
    return {
        "steps": [{"name": "content", "page_id": "chapter", "url": url,
                   "structured": {"content": "占位图"}, "runtime": {}}],
        "pages": [{"id": "chapter", "url": url, "html": html, "origin": "engine",
                   "page_layer": {"layer": layer}}],
    }


def _rendered_result(*, extra: dict | None = None) -> dict:
    got = {
        "steps": [{"name": "content", "page_id": "chapter",
                   "url": "https://x.com/1.html",
                   "structured": {"content": "真图 34 张"}, "runtime": {"globals": []}}],
        # `rendered: True` + `render_js: False` 才是「渲染出的 DOM」
        "pages": [{"id": "chapter", "url": "https://x.com/1.html",
                   "html": "<html>rendered</html>", "origin": "engine",
                   "rendered": True, "render_js": False,
                   "page_layer": {"layer": "L3"}}],
        "settled": True,
        "settle_reason": "quiet",
        "settle_idle_ms": 900,
    }
    if extra:
        got.update(extra)
    return got


class RenderKeyTests(unittest.TestCase):
    def test_option_is_appended_in_the_same_grammar_the_user_writes(self):
        self.assertEqual(render_key("content", "https://x.com/1.html"),
                         '--https://x.com/1.html,{"webView":true}')
        self.assertEqual(render_key("toc", "https://x.com/list"),
                         '++https://x.com/list,{"webView":true}')
        # 「详情」那一步在 key 语法里叫 info，没前缀
        self.assertEqual(render_key("bookUrl", "https://x.com/b/1"),
                         'https://x.com/b/1,{"webView":true}')

    def test_existing_options_are_merged_not_doubled(self):
        """已有选项要并进同一段：原来「见 `,{` 就原样返回」，带 method 的地址会静默丢掉渲染。"""
        self.assertEqual(
            render_key("content", 'https://x.com/1.html,{"method":"POST"}'),
            '--https://x.com/1.html,{"method":"POST","webView":true}')
        already = 'https://x.com/1.html,{"webView":true}'
        self.assertEqual(render_key("content", already), "--" + already)


class ProbeEligibilityTests(unittest.TestCase):
    def test_blocked_rendered_or_addressless_pages_are_not_probed(self):
        cases = [
            (_result(layer="L3", url="https://x.com/1.html",
                     html="<html>请完成人机验证</html>"), "skipped", "拦"),
            (_result(layer="L2", url=""), "skipped", "没有页面地址"),
        ]
        for result, status, reason in cases:
            with self.subTest(status=status, reason=reason):
                got, why = DM.render_eligibility(
                    result["steps"][0], result["pages"][0])
                self.assertEqual(got, status)
                self.assertIn(reason, why)

        page = _rendered_result()["pages"][0]
        got, why = DM.render_eligibility({"url": "https://x.com/1.html"}, page)
        self.assertEqual(got, "already")
        self.assertIn("已经是渲染后", why)

    def test_render_upgrade_swaps_in_the_rendered_material(self):
        """静态材料没产出可用结果后：画面上有地址就能渲染，不再由 verdict 预判。"""
        rendered = _rendered_result()
        seen = {}

        def fake_runner(source, key, **kw):
            seen["key"] = key
            return rendered

        out = DM.upgraded_material(
            _job(_result(layer="L1", url="https://x.com/1.html")), "j", "content",
            runner=fake_runner)
        self.assertEqual(seen["key"], '--https://x.com/1.html,{"webView":true}')
        self.assertEqual(out["html"], "<html>rendered</html>")
        # 渲染过 = `material_kind` 由引擎侧判成 rendered_dom；消费侧不自己推断
        self.assertEqual(out["kind"], MATERIAL_RENDERED_DOM)
        self.assertEqual(out["settle_reason"], "quiet")
        self.assertEqual(out["settle_idle_ms"], 900)
        self.assertIn("cost_sec", out)

    def test_why_it_could_not_upgrade_is_kept_without_retry(self):
        """升不了要留住原因，且一次失败不偷偷重试（每段最多一次探测）。"""
        out = DM.upgraded_material(
            _job(_result(layer="L2", url="")), "j", "content",
            runner=lambda *a, **k: {})
        self.assertIn("渲染不了", out["skipped"])
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise RuntimeError("浏览器起不来")

        out2 = DM.upgraded_material(
            _job(_result(layer="L2", url="https://x.com/1.html")), "j", "content",
            runner=boom)
        self.assertEqual(len(calls), 1)
        self.assertIn("浏览器起不来", out2["skipped"])


class RenderStepTests(unittest.TestCase):
    """按步探测的公共契约：状态、事件与未稳定原因都要走到调用方。"""

    MATERIAL = {
        "html": "<html>rendered</html>", "base_url": "https://x.com/1.html",
        "result": {"rendered": 1, "render_js": False, "render_reason": "",
                   "settled": True, "settle_reason": "quiet", "settle_idle_ms": 900},
        "kind": MATERIAL_RENDERED_DOM, "settled": True,
        "settle_reason": "quiet", "settle_idle_ms": 900,
        "structured": {"content": "真图"}, "runtime": {},
        "step_row": {"name": "content", "page_id": "chapter",
                     "url": "https://x.com/1.html", "structured": {"content": "真图"},
                     "runtime": {}},
        "page": {"id": "chapter", "url": "https://x.com/1.html",
                 "html": "<html>rendered</html>", "origin": "engine",
                 "rendered": True, "render_js": False,
                 "page_layer": {"layer": "L3"}},
        "cost_sec": 1.0,
    }

    def test_already_rendered_does_not_run_engine(self):
        from unittest import mock

        page = {"id": "chapter", "url": "https://x.com/1.html", "html": "<html>r</html>",
                "origin": "engine", "rendered": True, "render_js": False,
                "page_layer": {"layer": "L3"}}
        job = _job({"steps": [{"name": "content", "page_id": "chapter",
                               "url": "https://x.com/1.html"}], "pages": [page]})
        with mock.patch.object(DM, "upgraded_material") as up:
            out = DM.render_step(job, "j", "content")
        self.assertEqual(out.status, "already")
        up.assert_not_called()

    def test_readable_page_is_still_eligible(self):
        """失败驱动：readable 不是「禁止渲染」，是否探测由上游失败触发。"""
        from unittest import mock

        with mock.patch.object(DM, "upgraded_material",
                               return_value=self.MATERIAL) as up:
            out = DM.render_step(_job(_result(layer="L1", url="https://x.com/1.html")),
                                 "j", "content")
        self.assertEqual(out.status, "upgraded")
        up.assert_called_once()

    def test_skip_reason_reaches_the_caller(self):
        from unittest import mock

        with mock.patch.object(DM, "upgraded_material",
                               return_value={"skipped": "浏览器起不来"}):
            out = DM.render_step(_job(_result(layer="L3", url="https://x.com/1.html")),
                                 "j", "content")
        self.assertEqual(out.status, "skipped")
        self.assertIn("浏览器起不来", out.reason)

    def test_unsettled_result_keeps_reason_and_idle_time(self):
        from unittest import mock

        material = {**self.MATERIAL, "settled": False,
                    "settle_reason": "mutation", "settle_idle_ms": 120}
        with mock.patch.object(DM, "upgraded_material", return_value=material):
            out = DM.render_step(_job(_result(layer="L3", url="https://x.com/1.html")),
                                 "j", "content")
        self.assertEqual(out.status, "upgraded")
        self.assertIn("DOM 还在变化", out.reason)
        self.assertIn("0.1 秒", out.reason)
        self.assertEqual(out.material["settle_reason"], "mutation")
        self.assertEqual(out.material["settle_idle_ms"], 120)

    def test_search_stage_is_never_rendered_by_page_url(self):
        from unittest import mock

        with mock.patch.object(DM, "upgraded_material") as up:
            out = DM.render_step(_job(_result(layer="L2", url="https://x.com/s")),
                                 "j", "search")
        self.assertEqual(out.status, "skipped")
        self.assertIn("关键词", out.reason)
        up.assert_not_called()


if __name__ == "__main__":
    unittest.main()
