# -*- coding: utf-8 -*-
"""页面导航壳事实：跳转目标、编码版同址。只做观测，不决定动作。"""

import unittest

from core.page_layer import classify_page, redirect_signal

SHELL = ('<html><meta charset="utf-8" /><title></title><div></div></html>'
         '<script> window.location.href ="/search?key=%E4%B8%AD%E6%96%87"; </script>')
URL = "https://example.com/search?key=中文"


class RedirectSignalTests(unittest.TestCase):
    def test_encoded_self_redirect_is_recorded(self):
        fact = redirect_signal(SHELL, URL)
        self.assertEqual(fact["kind"], "script_location")
        self.assertEqual(fact["target"], "https://example.com/search?key=%E4%B8%AD%E6%96%87")
        self.assertTrue(fact["needs_url_encoding"])
        verdict = classify_page(SHELL, "list", page_url=URL)
        self.assertEqual(verdict["navigation"]["kind"], "script_location")

    def test_url_options_do_not_confuse_the_comparison(self):
        fact = redirect_signal(SHELL, URL + ',{"webView":true}')
        self.assertTrue(fact["needs_url_encoding"])

    def test_normal_page_has_no_navigation_fact(self):
        html = '<div class="list"><a href="/comic/1.html">title</a></div>'
        self.assertIsNone(redirect_signal(html, "https://example.com/search?key=x"))
        self.assertNotIn("navigation", classify_page(html, "list", page_url="https://example.com/"))

    def test_other_target_is_not_encoding_variant(self):
        html = '<div></div><script>location.href="/login"</script>'
        fact = redirect_signal(html, "https://example.com/search?key=x")
        self.assertIsNotNone(fact)
        self.assertFalse(fact["needs_url_encoding"])


if __name__ == "__main__":
    unittest.main()
