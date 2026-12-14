# -*- coding: utf-8 -*-
"""正文图片地址：URL 选项里的引号不能被当成属性结束引号。"""
import unittest

from core.content_images import content_image_urls
from core.urls import RuleCarrier


OPTIONS = '{"headers":{"Referer":"https://a.com/"}}'


class ContentImageTests(unittest.TestCase):
    def test_src_options_survive_trailing_attributes_and_bare_form(self):
        html = '<img class="x" src="https://a.com/1.webp,%s" alt="图">' % OPTIONS
        urls = content_image_urls(html)
        self.assertEqual(urls, ["https://a.com/1.webp," + OPTIONS])
        carrier = RuleCarrier.parse(urls[0], strict=False)
        self.assertEqual(carrier.selector, "https://a.com/1.webp")
        self.assertEqual(carrier.options["headers"]["Referer"], "https://a.com/")

        # 没有 <img> 时裸地址走同一份配对：选项里嵌的 Referer 不会被当成第二张图
        bare = content_image_urls("https://a.com/2.webp," + OPTIONS)
        self.assertEqual(bare, ["https://a.com/2.webp," + OPTIONS])
        # src 没选项、后面的属性才有 `,{`：不能把属性卷进地址
        self.assertEqual(
            content_image_urls('<img src="https://a.com/3.webp" data-x="a,{b}">'),
            ["https://a.com/3.webp"])


if __name__ == "__main__":
    unittest.main()
