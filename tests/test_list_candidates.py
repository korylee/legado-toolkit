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