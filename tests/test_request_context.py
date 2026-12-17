# -*- coding: utf-8 -*-
"""RequestIdentity：保存后请求条件的唯一来源。"""
import unittest

from core import request_context


class RequestContextTests(unittest.TestCase):
    def test_identity_url_comes_from_the_result_step_not_the_input(self):
        """两个入口只认引擎结果里的实际地址：不拿关键词或规则模板冒充。"""
        src = {"bookSourceUrl": "https://a.com",
               "searchUrl": "https://a.com/s?q={{key}}"}
        result = {"steps": [{"name": "search", "url": "https://a.com/s?q=%E6%88%91"}]}
        ident = request_context.request_identity_from_result(
            src, "search", result, key="我")
        self.assertEqual(ident.url, "https://a.com/s?q=%E6%88%91")
        self.assertEqual(ident.key, "我")
        # 结果里没有这一步：地址留空，不退回规则模板/关键词
        missing = request_context.request_identity_from_result(
            src, "search", {"steps": []}, key="我")
        self.assertEqual(missing.url, "")

    def test_rule_has_webview_from_source(self):
        src = {"ruleToc": {"chapterUrl": '@href##$##,{"webView":true}'}}
        self.assertTrue(request_context.rule_has_webview(src, "content"))
        self.assertFalse(request_context.rule_has_webview({"ruleContent": {}}, "content"))
        self.assertFalse(request_context.rule_has_webview(
            {"ruleToc": {"chapterUrl": '@href##$##,{"webView":false}'}}, "content"))
        self.assertFalse(request_context.rule_has_webview(
            {"ruleToc": {"chapterUrl": "https://x/webview/page"}}, "content"))
        # toc 回落 bookUrl：规则与请求身份读同一张 URL 规则表
        fallback = {"ruleSearch": {"bookUrl": 'tag.a@href##$##,{"webView":true}'}}
        self.assertTrue(request_context.rule_has_webview(fallback, "toc"))
        ident = request_context.request_identity_from_result(
            fallback, "toc", {"steps": [{"name": "toc", "url": "https://x/toc"}]})
        self.assertTrue(ident.web_view)

    def test_effective_request_aligns_conditions(self):
        src = {"ruleToc": {"chapterUrl": '@href##$##,{"webView":true}'}}
        a = request_context.effective_request(
            "content", src, rendered=False,
            url="https://x/chapter/1", base_url="https://x")
        b = request_context.effective_request(
            "content", src, rendered=False,
            url="https://x/chapter/1", base_url="https://x")
        self.assertEqual(a.key, b.key)
        self.assertIn("webView", a.key)

    def test_json_candidate_allowed(self):
        src = {"ruleToc": {"chapterUrl": '@href##$##,{"webView":true}'}}
        self.assertFalse(request_context.json_candidate_allowed("json_body", src, "content"))
        self.assertTrue(request_context.json_candidate_allowed("json_body", {}, "content"))
        self.assertFalse(request_context.json_candidate_allowed(
            "rendered_dom", {}, "content", rendered=True))

    def test_request_headers_include_url_option_headers(self):
        """「保存后实际会带的头」只有一个算法：源级 + 缺省 UA + 地址选项里的 headers。"""
        from core.request_context import request_headers

        src = {"bookSourceUrl": "https://a.com", "header": ""}
        self.assertIn("User-Agent", request_headers(src))
        with_ref = request_headers(
            src, 'https://a.com/1.webp,{"headers":{"Referer":"https://a.com/"}}')
        self.assertEqual(with_ref.get("Referer"), "https://a.com/")

    def test_new_source_shell_header_matches_acceptance_request(self):
        """新源壳写下的默认 header 就是验收请求实际使用的头，不能各补各的 UA。"""
        import json

        from core.build import build_source, new_source_shell, seed_source_shell
        from core.constants import DEFAULT_UA

        shell = new_source_shell("https://a.com", "A", 2)
        self.assertEqual(shell["bookSourceUrl"], "https://a.com")
        self.assertEqual(shell["bookSourceName"], "A")
        self.assertEqual(shell["bookSourceType"], 2)
        for group in ("ruleSearch", "ruleBookInfo", "ruleToc", "ruleContent"):
            self.assertEqual(shell[group], {})
        header = json.loads(shell["header"])
        self.assertEqual(header["User-Agent"], DEFAULT_UA)
        self.assertEqual(request_context.request_headers(shell)["User-Agent"],
                         header["User-Agent"])

        analysis = {k: ("r-" + k) for k in
                    ("bookList", "name", "bookUrl", "author", "coverUrl",
                     "intro", "note")}
        seeded = seed_source_shell(
            {"header": {"User-Agent": "custom-ua", "Referer": "https://a.com/"}})
        self.assertEqual(json.loads(seeded["header"]),
                         {"User-Agent": "custom-ua", "Referer": "https://a.com/"})
        built = build_source("https://a.com/search?q=x", "x", analysis, "A", 2)
        self.assertEqual(built["header"], shell["header"])
        self.assertEqual(built["ruleContent"], {"imageStyle": "FULL"})
        self.assertEqual(built["ruleSearch"]["bookList"], "r-bookList")

    def test_generate_source_seeds_header_and_keeps_draft_header(self):
        """`/generate-source` 从唯一源壳起步；已有草稿重新生成时保留用户自己的 header。"""
        import asyncio
        import json
        from unittest import mock

        from backend.api.rules import generate_source
        from backend.schemas import GenerateSourceRequest
        from core.constants import DEFAULT_UA

        submitted = {}

        def fake_submit(kind, payload=None, **kw):
            submitted.update({"kind": kind, "payload": payload or {}})
            return "gen-job"

        url = "https://example.com/search?q=x"
        with mock.patch("backend.api.rules.runner.submit", side_effect=fake_submit):
            asyncio.run(generate_source(GenerateSourceRequest(
                url=url, book_source_type=2)))
            seeded = submitted["payload"]["source"]
            draft = {"bookSourceUrl": "https://example.com", "bookSourceName": "草稿",
                     "bookSourceType": 0, "ruleSearch": {"bookList": "old"},
                     "header": json.dumps({"User-Agent": "custom-ua"})}
            asyncio.run(generate_source(GenerateSourceRequest(
                url=url, source=draft)))
            kept = submitted["payload"]["source"]
            no_ua = {"bookSourceUrl": "https://example.com",
                     "header": json.dumps({"Referer": "https://example.com/"})}
            asyncio.run(generate_source(GenerateSourceRequest(
                url=url, source=no_ua)))
            added_ua = submitted["payload"]["source"]

        self.assertEqual(seeded["bookSourceName"], "https://example.com")
        self.assertEqual(seeded["bookSourceType"], 2)
        self.assertEqual(json.loads(seeded["header"])["User-Agent"], DEFAULT_UA)
        self.assertEqual(
            request_context.request_headers(seeded)["User-Agent"], DEFAULT_UA)
        self.assertEqual(kept["header"], draft["header"])
        self.assertEqual(kept["ruleSearch"], {"bookList": "old"})
        self.assertEqual(kept["bookSourceName"], "草稿")
        merged = json.loads(added_ua["header"])
        self.assertEqual(merged["Referer"], "https://example.com/")
        self.assertEqual(merged["User-Agent"], DEFAULT_UA)
        self.assertEqual(request_context.request_headers(added_ua), merged)
