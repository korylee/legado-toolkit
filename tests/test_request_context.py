# -*- coding: utf-8 -*-
"""RequestContext：保存后请求条件的唯一来源。"""
import unittest

from core import request_context


class RequestContextTests(unittest.TestCase):
    def test_rule_has_webview_from_source(self):
        src = {"ruleToc": {"chapterUrl": '@href##$##,{"webView":true}'}}
        self.assertTrue(request_context.rule_has_webview(src, "content"))
        self.assertFalse(request_context.rule_has_webview({"ruleContent": {}}, "content"))
        self.assertFalse(request_context.rule_has_webview(
            {"ruleToc": {"chapterUrl": '@href##$##,{"webView":false}'}}, "content"))
        self.assertFalse(request_context.rule_has_webview(
            {"ruleToc": {"chapterUrl": "https://x/webview/page"}}, "content"))

    def test_effective_request_aligns_conditions(self):
        src = {"ruleToc": {"chapterUrl": '@href##$##,{"webView":true}'}}
        a = request_context.effective_request(
            "content", src, material_kind="json_body", rendered=False,
            url="https://x/chapter/1", base_url="https://x")
        b = request_context.effective_request(
            "content", src, material_kind="json_body", rendered=False,
            url="https://x/chapter/1", base_url="https://x")
        self.assertEqual(a.key, b.key)
        self.assertIn("webView", a.key)
        self.assertFalse(a.matches_saved)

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
