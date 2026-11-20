# -*- coding: utf-8 -*-
"""`core/repair/knowledge.py`：知识文件加载 / 按 marker+scope 命中 / 进提示词。

钉的是「数据驱动」这条路本身：改 JSON 就能让提示词多一条经验，不改代码。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.repair.knowledge import load_lessons, match_lessons
from core.repair.suggest import build_batch_prompt

DOC = {
    "version": 1,
    "lessons": [
        {"id": "toc-marker", "steps": ["toc"], "markers": ["comics-chapters"],
         "scope": "cms", "tip": "章节在 a.comics-chapters__item 内",
         "why": "不给会把推荐列表当章节", "status": "active"},
        {"id": "site-only", "steps": ["toc"], "markers": [], "scope": "site",
         "host": "example.com", "tip": "本站特供", "status": "active"},
        {"id": "retired-one", "steps": ["toc"], "markers": ["x"], "tip": "旧经验",
         "status": "retired", "retired_reason": "类名改版后失效"},
        {"id": "", "steps": ["toc"], "tip": "缺 id 应被跳过"},
        {"steps": ["toc"], "tip": "缺 id 应被跳过"},
        {"id": "no-tip", "steps": ["toc"], "tip": ""},
    ],
}


def _write(tmp: Path, doc) -> Path:
    p = tmp / "lessons.json"
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return p


class LoadTests(unittest.TestCase):
    def test_bad_entries_skipped_with_warnings(self):
        with tempfile.TemporaryDirectory() as d:
            p = _write(Path(d), DOC)
            ls = load_lessons(p)
        ids = [e["id"] for e in ls.lessons]
        self.assertIn("toc-marker", ids)
        self.assertIn("site-only", ids)
        self.assertIn("retired-one", ids, "retired 要加载进来、由 match 再筛")
        self.assertNotIn("no-tip", ids, "缺 tip 的跳过")
        self.assertTrue(any("缺 id" in w for w in ls.warnings))
        by_id = {e["id"]: e for e in ls.lessons}
        self.assertEqual(by_id["toc-marker"]["why"], "不给会把推荐列表当章节", "why 随条目自足保存")
        self.assertEqual(by_id["retired-one"]["retired_reason"], "类名改版后失效",
                         "退役理由也在条目里，不指外部")

    def test_missing_file_is_empty_not_error(self):
        ls = load_lessons(Path(tempfile.gettempdir()) / "no-such-lessons-xyz.json")
        self.assertEqual(ls.lessons, [])
        self.assertEqual(ls.warnings, [])

    def test_malformed_json_reports_warning(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lessons.json"
            p.write_text("{\"lessons\": [::not json::", encoding="utf-8")
            ls = load_lessons(p)
        self.assertEqual(ls.lessons, [])
        self.assertTrue(ls.warnings and "解析失败" in ls.warnings[0])


class MatchTests(unittest.TestCase):
    def _lessons(self):
        with tempfile.TemporaryDirectory() as d:
            return load_lessons(_write(Path(d), DOC)).lessons

    def test_marker_gates_injection(self):
        ls = self._lessons()
        hit = match_lessons({"step": "toc", "html": "<div class=comics-chapters>"}, ls)
        self.assertEqual([e["id"] for e in hit], ["toc-marker"])
        miss = match_lessons({"step": "toc", "html": "<div class=other>"}, ls)
        self.assertEqual(miss, [], "页面没这个标记就不注入")

    def test_site_scope_needs_host_match(self):
        ls = self._lessons()
        hit = match_lessons({"step": "toc", "html": "",
                             "book_source_url": "https://example.com/x"}, ls)
        self.assertIn("site-only", [e["id"] for e in hit])
        miss = match_lessons({"step": "toc", "html": "",
                              "book_source_url": "https://other.com/x"}, ls)
        self.assertNotIn("site-only", [e["id"] for e in miss])

    def test_retired_never_injected(self):
        ls = self._lessons()
        hit = match_lessons({"step": "toc", "html": "x"}, ls)
        self.assertNotIn("retired-one", [e["id"] for e in hit])


class PromptIntegrationTests(unittest.TestCase):
    def test_lesson_reaches_prompt_only_when_marker_present(self):
        ctx_on = {"step": "toc", "step_label": "章节列表",
                  "html": "<div class=comics-chapters>",
                  "fields": [{"field": "chapter_list", "want_label": "章节列表", "kind": "list"}]}
        ctx_off = dict(ctx_on, html="<div class=other>")
        self.assertIn("已验证的经验", build_batch_prompt(ctx_on))
        self.assertNotIn("已验证的经验", build_batch_prompt(ctx_off))


if __name__ == "__main__":
    unittest.main()
