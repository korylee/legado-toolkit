# -*- coding: utf-8 -*-
"""列表 / 容器类目标的确定性候选：只做「像不像」的初筛，可用性交引擎。"""
from __future__ import annotations

import unittest

from core.repair.list_candidates import list_candidates


class TocCandidateTests(unittest.TestCase):
    HTML = ("<html><body><div id=\"chapter-items\">"
            + "".join('<div class="item"><a href="/user/page_direct?id=%d">第%d话</a></div>'
                      % (i, i) for i in range(5))
            + "</div></body></html>")

    def test_positional_candidate_when_same_shape_in_sibling_blocks(self):
        """同形容器分处同构父块（章节块/推荐位）时，用「倒数第 N 个父块」的普通 CSS 定位。"""
        html = ("<html><body><main>"
                '<section class="mt-8"><h2>最新章节</h2><ul class="grid grid-cols-5">'
                + "".join('<li><a href="/comic/1/%d.html">第%d话</a></li>' % (i, i) for i in range(3))
                + '</ul></section>'
                '<section class="mt-8"><h2>章节目录</h2><ul class="grid grid-cols-5">'
                + "".join('<li><a href="/comic/1/%d.html">第%d话</a></li>' % (i, i) for i in range(6))
                + '</ul></section>'
                '<section class="mt-8"><h2>猜你喜欢</h2><ul class="grid">'
                '<li><a href="/comic/9/1.html">推荐</a></li></ul></section>'
                "</main></body></html>")
        got = list_candidates("toc", html)
        self.assertTrue(got)
        self.assertEqual(got[0]["items"], 6)
        self.assertTrue(got[0]["rules"]["chapter_list"].startswith(
            "section.mt-8:nth-last-of-type(2) > ul.grid.grid-cols-5 > li"))

    def test_detects_chapter_list(self):
        got = list_candidates("toc", self.HTML)
        self.assertTrue(got)
        rules = got[0]["rules"]
        self.assertEqual(rules["chapter_list"], "div#chapter-items > div")
        self.assertEqual(rules["chapter_name"], "a@text")
        self.assertEqual(rules["chapter_url"], "a@href")

    def test_two_links_are_not_a_toc(self):
        html = ('<div id="nav"><div><a href="/a">上一页</a></div>'
                '<div><a href="/b">下一页</a></div></div>')
        self.assertEqual(list_candidates("toc", html), [])


class SearchCandidateTests(unittest.TestCase):
    HTML = ('<html><body><div class="list">'
            + "".join('<div class="card"><a href="/comic/%d">书%d</a></div>' % (i, i)
                      for i in range(3))
            + "</div></body></html>")

    def test_detects_book_list(self):
        got = list_candidates("search", self.HTML)
        self.assertTrue(got)
        rules = got[0]["rules"]
        self.assertEqual(rules["book_list"], "div.list > div")
        self.assertEqual(rules["book_url"], "a@href")
        self.assertEqual(rules["name"], "a@text")

    def test_links_with_unrelated_prefixes_are_rejected(self):
        html = ('<div class="list">'
                + "".join('<div class="card"><a href="/a/%d">x</a></div>' % i
                          for i in range(3))
                + "</div>")
        self.assertEqual(list_candidates("search", html), [])


class SingleResultTests(unittest.TestCase):
    """搜索页只出 1 条结果：靠「条目文本含搜索词」放行（单条没有同前缀可验）。"""

    HTML = ('<html><body><div class="cate-comic-list">'
            '<div class="common-comic-item"><a href="/comic/32944.html">绍宋</a></div>'
            '</div></body></html>')

    def test_single_result_with_keyword(self):
        books = [c for c in list_candidates("search", self.HTML, keyword="绍宋")
                 if "/comic/" in c["prefix"]]
        self.assertTrue(books)
        self.assertEqual(books[0]["items"], 1)

    def test_single_result_without_keyword_is_rejected(self):
        self.assertEqual(
            [c for c in list_candidates("search", self.HTML) if "/comic/" in c["prefix"]], [])
        self.assertEqual(
            [c for c in list_candidates("search", self.HTML, keyword="别的")
             if "/comic/" in c["prefix"]], [])


class CssHoldsTests(unittest.TestCase):
    """跨页证据是**纯判断**：只看「这条 CSS 在别的页面上是否仍然唯一且取得到」。"""

    def test_single_container_holds_and_duplicate_container_does_not(self):
        from core.repair.list_candidates import css_holds_on

        rules = {"chapter_list": "ul.grid.grid-cols-5 > li"}
        one = '<ul class="grid grid-cols-5">' + "".join(
            '<li class="c"><a href="/1/%d.html">第%d话</a></li>' % (i, i) for i in range(3)) + "</ul>"
        self.assertTrue(css_holds_on(one, rules))
        self.assertFalse(css_holds_on(one + one, rules))
        # 数据判据本来就自适应：一律判成立
        self.assertTrue(css_holds_on(one + one, {"chapter_list": "@js:whatever"}))