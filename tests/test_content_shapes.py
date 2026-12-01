# -*- coding: utf-8 -*-
"""编码类正文的确定性生成（`core/repair/content_shapes`）。"""
import base64
import unittest

from core.repair.content_shapes import (candidates, content_value_is_structural,
                                         detect, detect_api_images,
                                         detect_json_images, detect_runtime_images, rule_for)

URLS = ["https://img.example.com/%d.jpg" % i for i in range(12)]
B64 = base64.b64encode("$qingtiandy$".join(URLS).encode()).decode()


class DetectTests(unittest.TestCase):

    def test_b64_list(self):
        html = '<script>var payload = "%s";</script>' % B64
        got = detect(html)
        self.assertEqual(got["shape"], "b64_list")
        self.assertEqual(got["var"], "payload")
        self.assertEqual(got["sep"], "$qingtiandy$")
        self.assertEqual(got["entries"], len(URLS))

    def test_b64_list_rule_carries_var_and_sep(self):
        rule = rule_for(detect('<script>var payload = "%s";</script>' % B64))["content"]
        self.assertIn("payload", rule)
        self.assertIn("$qingtiandy$", rule)
        self.assertIn("java.base64Decode", rule)
        # 按变量名定位、再找它后面的引号（页面可能写成 `var X = "…"`，带空格）
        self.assertIn("indexOf('payload')", rule)
        self.assertIn("String.fromCharCode(34)", rule)

    def test_relative_only_is_not_recognised(self):
        """全是相对路径 = 缺主机，硬拼会写错源：宁可不认，交给模型/人工（不猜）。"""
        b64 = base64.b64encode(
            "$qingtiandy$".join("/static/a%d.jpg" % i for i in range(12)).encode()).decode()
        self.assertIsNone(detect('<script>var payload = "%s";</script>' % b64))

    def test_plain_dom_is_none(self):
        self.assertIsNone(detect('<div id="content"><img src="a.jpg"></div>'))

    def test_dom_container(self):
        """正文图在 DOM 里：取干净图最多的容器，生成 `容器@html`。"""
        html = ('<div class="recommend"><img src="https://a/cover1.jpg">'
                '<img src="https://a/cover2.jpg"></div>'
                '<div class="reader-pages">'
                '<img src="https://a/1.jpg"><img src="https://a/2.jpg">'
                '<img src="https://a/3.jpg"></div>')
        got = detect(html)
        self.assertEqual(got["shape"], "dom_container")
        self.assertEqual(got["selector"], "div.reader-pages")
        self.assertEqual(rule_for(got)["content"], "div.reader-pages@html")

    def test_repeated_image_wrapper_beats_dense_promo_block(self):
        """重复图片父容器：子节点是连续的 page 图时，父级是真正文，不能被当外壳丢掉；
        一个高密度但非正文的推广块不能靠图片数量胜出。"""
        promo = ''.join(
            '<li><img src="https://cdn.example/promo/%d.png"></li>' % i
            for i in range(1, 9))
        pages = ''.join(
            '<div class="page"><img class="lazy" data-original="https://cdn.example/comic/%d.jpg" '
            'src="https://cdn.example/placeholder.gif"></div>' % i
            for i in range(1, 13))
        html = ('<ul class="promo-block">' + promo + '</ul>'
                '<div class="article-body">' + pages + '</div>')
        got = detect(html)
        self.assertEqual(got["shape"], "dom_container")
        self.assertEqual(got["selector"], "div.article-body")
        self.assertEqual(got["image_attr"], "data-original")
        self.assertEqual(rule_for(got)["content"],
                         "div.article-body@tag.img@data-original")

    def test_lazy_dom_uses_attribute_rule(self):
        """懒加载正文：按懒加载属性直取（裸地址行），不退化成 @html。"""
        html = ('<div class="reader-pages">'
                '<img class="lazy" data-original="https://a/1.jpg" src="https://a/x.gif">'
                '<img class="lazy" data-original="https://a/2.jpg" src="https://a/x.gif">'
                '<img class="lazy" data-original="https://a/3.jpg" src="https://a/x.gif">'
                '</div>')
        got = detect(html)
        self.assertEqual(got["shape"], "dom_container")
        self.assertEqual(got["image_attr"], "data-original")
        self.assertEqual(rule_for(got)["content"],
                         "div.reader-pages@tag.img@data-original")

    def test_noise_only_page_is_none(self):
        """只有封面/图标 → 不算正文容器（否则「推荐位封面墙」会被当成正文）。"""
        html = ('<div class="recommend"><img src="https://a/cover1.jpg">'
                '<img src="https://a/logo.png"></div>')
        self.assertIsNone(detect(html))

    def test_related_covers_are_not_content(self):
        """链到别的书的推荐封面不算正文（实测 qwmh 详情页 `ul.col_3_1` 误判）。"""
        html = ('<ul class="col_3_1">'
                '<li><a href="/comic/62787/"><img src="https://p/1_small.jpg"></a></li>'
                '<li><a href="/comic/62106/"><img src="https://p/2_small.jpg"></a></li>'
                '</ul>')
        self.assertIsNone(detect(html))

    def test_content_value_without_image_structure_is_not_an_anchor(self):
        promo = ('<div class="promo">'
                 '<img src="https://cdn.example/assets/202002230109475103.png">'
                 '<img src="https://cdn.example/assets/202002230110417724.png"></div>')
        pages = ('<div class="pages">'
                 + ''.join('<img data-original="https://cdn.example/comic/%d.jpg" src="p.gif">' % i
                           for i in range(1, 5)) + '</div>')
        self.assertFalse(content_value_is_structural(promo))
        self.assertTrue(content_value_is_structural(pages))
        self.assertTrue(content_value_is_structural("第一章 正文"))

    def test_unknown_shape_raises(self):
        with self.assertRaises(ValueError):
            rule_for({"shape": "nope"})


class DeriveContentTests(unittest.TestCase):
    def test_derive_content_from_result_shape(self):
        from core.repair.content_shapes import derive_content_from_result

        # 裸地址行不再被包装（webJs 应直接产最终正文）；HTML/文本 → 恒等透传
        self.assertEqual(derive_content_from_result("https://s1/a\nhttps://s1/b"), "")
        self.assertEqual(derive_content_from_result("<img src='x'>"), "@js:result")
        self.assertEqual(derive_content_from_result("第一章 风起\n正文段落"), "@js:result")


class ApiImagesTests(unittest.TestCase):
    """静态 HTML 没图：从引用的 JS 里发现图片接口，**实调验证**后才认。"""

    HTML = '<script src="/static/js/chapter.js"></script>'
    JS = ("$.get(`/api/comic/image/${this.cleanChapterId}"
          "?page=${this.currentPage}&page_size=${this.pageSize}`)")
    BODY = '{"data":{"images":[{"url":"https://tu.x/1.jpg"},{"url":"https://tu.x/2.jpg"}]}}'

    def _fetch(self, body):
        def fetch_js(url):
            if url.endswith("chapter.js"):
                return self.JS
            if "/api/comic/image/123" in url:
                return body
            return ""
        return fetch_js

    def test_detects_and_verifies(self):
        got = detect_api_images(self.HTML, "https://www.mhtmh.com/comic/1/123",
                                fetch_js=self._fetch(self.BODY))
        self.assertEqual(got["shape"], "api_images")
        self.assertEqual(got["path"], "/api/comic/image/{id}")
        rule = rule_for(got)["content"]
        self.assertIn("java.ajax", rule)
        self.assertIn("{id}", rule)
        self.assertIn("String.fromCharCode", rule)

    def test_no_images_from_api_is_not_recognised(self):
        got = detect_api_images(self.HTML, "https://www.mhtmh.com/comic/1/123",
                                fetch_js=self._fetch('{"data":{}}'))
        self.assertIsNone(got)


class CandidatesTests(unittest.TestCase):
    """候选管道：静态形态优先；静态认不出才做接口发现；都没有就空（回退模型）。"""

    def test_static_shape_wins(self):
        html = '<script>var payload = "%s";</script>' % B64
        got = candidates(html, "https://x/1", fetch_js=lambda u: "")
        self.assertEqual([c["shape"] for c in got], ["b64_list"])
        self.assertIn("java.base64Decode", got[0]["content"])

    def test_api_used_when_static_absent(self):
        got = candidates(ApiImagesTests.HTML, "https://www.mhtmh.com/comic/1/123",
                         fetch_js=ApiImagesTests()._fetch(ApiImagesTests.BODY))
        self.assertEqual([c["shape"] for c in got], ["api_images"])
        self.assertIn("java.ajax", got[0]["content"])

    def test_none_when_nothing_matches(self):
        self.assertEqual(candidates("<p>hi</p>", "https://x/1",
                                    fetch_js=lambda u: ""), [])



class JsonRuntimeImageTests(unittest.TestCase):
    def test_json_images_detected_and_rule(self):
        import json
        body = json.dumps({"cdnurl": "", "chapter_images": URLS,
                           "comic_image": "https://tu/x.webp"})
        got = detect_json_images(body)
        self.assertEqual((got["shape"], got["key"]), ("json_images", "chapter_images"))
        rule = rule_for(got)["content"]
        self.assertTrue(rule.startswith("@js:"))
        self.assertIn("chapter_images", rule)

    def test_runtime_images_needs_owner(self):
        rt = {"globals": [{"name": "params", "keys": ["chapter_images"]}],
              "page_vars": {"chapter_images": {"type": "Array", "n": len(URLS),
                                               "first": URLS[0]}}}
        got = detect_runtime_images(rt)
        self.assertEqual((got["obj"], got["key"]), ("params", "chapter_images"))
        webjs = rule_for(got)["webJs"]
        self.assertTrue(webjs.startswith("result = "))
        self.assertIn("chapter_images", webjs)
        # 没有明确属主：不写死变量名，宁可不认（回退模型）
        self.assertIsNone(detect_runtime_images(
            {"page_vars": {"x": {"type": "Array", "n": 9, "first": URLS[0]}},
             "globals": []}))

    def test_json_images_gated_by_flag(self):
        """json_body 候选可被 json_ok=False 关掉（源走 webView 时不能用 JSON 解析）。"""
        import json
        body = json.dumps({"chapter_images": URLS})
        self.assertEqual(candidates(body, "https://x/chapter/1", json_ok=False), [])
        self.assertEqual(candidates(body, "https://x/chapter/1", json_ok=True)[0]["shape"],
                         "json_images")

    def test_json_images_prefers_nonempty_array(self):
        """空数组（chapter_local_images）不参与，选到有真地址的 chapter_images。"""
        import json
        body = json.dumps({"chapter_local_images": [], "images_base64": False,
                           "chapter_images": URLS})
        got = detect_json_images(body)
        self.assertEqual(got["key"], "chapter_images")
        self.assertFalse(got["b64"])

    def test_json_images_base64_gateway_uses_host(self):
        """images_base64=True 且值是裸 base64：规则用 images_hosts + '/' + 值。"""
        import json
        body = json.dumps({"images_base64": True,
                           "images_hosts": ["https://two.mhpic.net"],
                           "chapter_images": ["L3Njb21pYy93b3hpYW5n", "L3Njb21pYy93b3hpYW4y"]})
        got = detect_json_images(body)
        self.assertEqual((got["b64"], got["host"]), (True, "https://two.mhpic.net"))
        rule = rule_for(got)["content"]
        self.assertIn("two.mhpic.net", rule)
        self.assertIn("chapter_images", rule)


if __name__ == "__main__":
    unittest.main()