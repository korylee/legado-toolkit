# -*- coding: utf-8 -*-
"""image_probe：三态能力探测（可用 / 无法判定 / 无地址）。"""
import unittest

from core.image_probe import probe_images

URL = "https://two.mhpic.net/L3Njb21pYy93b3hpYW5namlhbmd6aGVuemhlbmdkZXNoaWxpeWluY2FuZ2Rhb2ppeGlhbi1ndWl4aWFvd3VzYXRvbWFveWVjaGEvMC8wLWx6ZzAvMS53ZWJw"


class RefererFake:
    def __call__(self, url, headers, timeout):
        if "Referer" in headers:
            return 200, "image/webp", 2048
        return 403, "text/html", 0


class All403Fake:
    def __call__(self, url, headers, timeout):
        return 403, "text/html", 0


SECOND = "https://two.mhpic.net/second.webp"


class SecondImageFake:
    """第一张图带 Referer 可加载；第二张按 second_ok 决定是否也能加载。"""

    def __init__(self, second_ok):
        self.second_ok = second_ok

    def __call__(self, url, headers, timeout):
        if "Referer" not in headers:
            return 403, "text/html", 0
        if not self.second_ok and url == SECOND:
            return 403, "text/html", 0
        return 200, "image/webp", 2048


class ImageProbeTests(unittest.TestCase):
    def test_referer_needed_is_usable_with_header(self):
        fact = probe_images([URL], base_url="https://www.manhuatuan.com/chapter/1",
                            fetch=RefererFake())
        self.assertEqual(fact.verdict, "usable")
        self.assertEqual(fact.required_header.get("Referer"),
                         "https://www.manhuatuan.com/chapter/1")

    def test_selected_header_is_confirmed_on_a_second_image(self):
        base_url = "https://www.manhuatuan.com/chapter/1"
        both = probe_images([URL, SECOND], base_url=base_url,
                            fetch=SecondImageFake(second_ok=True))
        self.assertEqual(both.verdict, "usable")
        self.assertIn(SECOND, [row["url"] for row in both.evidence])
        # 只在第一张图可用 → 不判源级缺头
        one = probe_images([URL, SECOND], base_url=base_url,
                           fetch=SecondImageFake(second_ok=False))
        self.assertEqual(one.verdict, "unverifiable")
        self.assertEqual(one.required_header, {})
        self.assertIn(SECOND, [row["url"] for row in one.evidence])


    def test_site_root_referer_preferred_and_options_stripped(self):
        fact = probe_images([URL],
                            base_url='https://www.manhuatuan.com/chapter/1,{\"webView\":true}',
                            site_url="https://www.manhuatuan.com",
                            fetch=RefererFake())
        self.assertEqual(fact.verdict, "usable")
        self.assertEqual(fact.required_header.get("Referer"), "https://www.manhuatuan.com/")

    def test_all_403_is_unverifiable_not_failure(self):
        fact = probe_images([URL], base_url="https://www.manhuatuan.com/chapter/1",
                            fetch=All403Fake())
        self.assertEqual(fact.verdict, "unverifiable")


class HeaderApplyTests(unittest.TestCase):
    """「补请求头」只有一个实现：图片级优先，装不下才写源级。"""

    def test_image_rule_has_no_backslash_and_carries_headers(self):
        from core.header_apply import image_level_rule

        rule = image_level_rule({"Referer": "https://a.com/"})
        self.assertTrue(rule.startswith("@js:(function(){var h=String(result)"))
        self.assertIn('{"headers":{"Referer":"https://a.com/"}}', rule)
        self.assertNotIn("\\", rule)

    def test_identity_rule_goes_image_level(self):
        from core.header_apply import apply_required_header

        src = {"bookSourceUrl": "https://a.com", "header": "",
               "ruleContent": {"content": "@js:result"}}
        out = apply_required_header(src, {"Referer": "https://a.com/"})
        self.assertEqual((out.status, out.scope, out.changed), ("applied", "image", True))
        self.assertEqual(src["ruleContent"]["content"], "@js:result")

    def test_non_image_rule_goes_source_level(self):
        from core.header_apply import apply_required_header

        src = {"bookSourceUrl": "https://a.com", "header": "",
               "ruleContent": {"content": "class.c@text"}}
        out = apply_required_header(src, {"Referer": "https://a.com/"})
        self.assertEqual((out.status, out.scope), ("applied", "source"))
        self.assertIn("Referer", out.source["header"])

    def test_failed_verification_rolls_back(self):
        from core.header_apply import apply_required_header

        src = {"bookSourceUrl": "https://a.com", "header": "",
               "ruleContent": {"content": "class.c@text"}}
        out = apply_required_header(src, {"Referer": "https://a.com/"},
                                    verify=lambda _s: (False, "链路回归"))
        self.assertEqual(out.status, "unverified")
        self.assertIs(out.source, src)
        self.assertIn("链路回归", out.reason)


class PerUrlBaselineTests(unittest.TestCase):
    """图片级 Referer 写在地址选项里时，探测基线要认它——否则会重复要求同一个头。"""

    class _RefererOnly:
        def __call__(self, url, headers, timeout):
            return (200, "image/webp", 3) if "Referer" in headers else (403, "text/html", 0)

    def _probe(self, url):
        from core.image_probe import probe_source_images

        src = {"bookSourceUrl": "https://a.com", "bookSourceType": 2, "header": ""}
        return probe_source_images(src, [url], "https://a.com/b/1.html",
                                   facts={"image_fetch": self._RefererOnly()})

    def test_header_in_url_options_is_already_satisfied(self):
        got = self._probe(URL + ',{"headers":{"Referer":"https://a.com/"}}')
        self.assertEqual(got.fact.verdict, "usable")
        self.assertEqual(got.fact.required_header, {})

    def test_without_options_the_header_is_still_required(self):
        got = self._probe(URL)
        self.assertEqual(got.fact.required_header.get("Referer"), "https://a.com/")


