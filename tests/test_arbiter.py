# -*- coding: utf-8 -*-
"""裁决口：只选序号；解析失败/模型失败一律 None（调用方回退）。"""
from __future__ import annotations

import unittest
from unittest import mock

from core.repair.arbiter import pick_content, pick_entries

OPTIONS = [
    {"selector": "div.gift",
     "facts": {"images": 8, "sample_urls": ["https://a/gift.png"],
               "classes": ["gift"], "near_text": "打赏"}},
    {"selector": "div.reader",
     "facts": {"images": 6, "sample_urls": ["https://b/1.jpg"],
               "classes": ["reader"], "near_text": "正文"}},
]


class PickContentTests(unittest.IsolatedAsyncioTestCase):
    async def test_picks_index(self):
        with mock.patch("core.repair.llm.LLMClient.chat",
                        new=mock.AsyncMock(return_value='{"index": 2, "reason": "reader"}')):
            got = await pick_content(OPTIONS)
        self.assertEqual(got, 1)

    async def test_invalid_output_is_none(self):
        with mock.patch("core.repair.llm.LLMClient.chat",
                        new=mock.AsyncMock(return_value="不知道")):
            got = await pick_content(OPTIONS)
        self.assertIsNone(got)

    async def test_model_error_is_none(self):
        with mock.patch("core.repair.llm.LLMClient.chat",
                        new=mock.AsyncMock(side_effect=RuntimeError("超时"))):
            got = await pick_content(OPTIONS)
        self.assertIsNone(got)

    async def test_single_option_needs_no_model(self):
        with mock.patch("core.repair.llm.LLMClient.chat",
                        new=mock.AsyncMock(side_effect=AssertionError("单条不该调模型"))):
            got = await pick_content(OPTIONS[:1])
        self.assertEqual(got, 0)


LIST_OPTIONS = [
    {"selector": "div.nav > a", "items": 2,
     "samples": [{"name": "作品要求", "url": "/custom/1"}],
     "keyword_hits": 0.0, "same_book": 0.0},
    {"selector": "#chapter-items > div", "items": 240,
     "samples": [{"name": "第1话", "url": "/32944/1.html"}],
     "keyword_hits": 0.0, "same_book": 1.0},
]


class PickEntriesTests(unittest.IsolatedAsyncioTestCase):
    async def test_picks_index(self):
        with mock.patch("core.repair.llm.LLMClient.chat",
                        new=mock.AsyncMock(return_value='{"index": 2}')):
            got = await pick_entries("toc", LIST_OPTIONS)
        self.assertEqual(got, 1)

    async def test_invalid_output_is_none(self):
        with mock.patch("core.repair.llm.LLMClient.chat",
                        new=mock.AsyncMock(return_value="{}")):
            got = await pick_entries("toc", LIST_OPTIONS)
        self.assertIsNone(got)

    async def test_error_is_none(self):
        with mock.patch("core.repair.llm.LLMClient.chat",
                        new=mock.AsyncMock(side_effect=RuntimeError("超时"))):
            got = await pick_entries("toc", LIST_OPTIONS)
        self.assertIsNone(got)