# -*- coding: utf-8 -*-
"""`scripts/distill_lessons.py`：从账本挖候选经验的判据（纯函数 `distill`）。

钉三件事：引擎通过的段才学；规则里的 class 要在大纲里出现过才算「形态标记」；
定不出标记的不产出（无前提的经验会污染所有页面）。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.jobs import run_events
from scripts.distill_lessons import distill


def _job(tmp: Path, *, stage_ok: bool, rule: str, prompt: str) -> dict:
    rd = tmp
    (rd / run_events.LLM_NAME).write_text(
        json.dumps({"step": "toc", "prompt": prompt, "response": "{}"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    result = {"stages": [{"stage": "toc", "ok": stage_ok,
                          "fields": [{"field": "chapter_url", "rule": rule}]}]}
    return {"id": "job1", "result_json": json.dumps(result, ensure_ascii=False), "run_dir": rd}


class DistillTests(unittest.TestCase):
    def test_marker_from_prompt_yields_candidate(self):
        with tempfile.TemporaryDirectory() as d:
            job = _job(Path(d), stage_ok=True,
                       rule="tag.a.comics-chapters__item@href",
                       prompt="… div .comics-chapters\n a .comics-chapters__item …")
            cands = distill([job])
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["markers"], ["comics-chapters__item"])
        self.assertEqual(cands[0]["steps"], ["toc"])
        self.assertEqual(cands[0]["status"], "proposed")
        self.assertTrue(cands[0]["why"], "候选自带 why（自足，不指 commit）")

    def test_failed_stage_not_learned(self):
        with tempfile.TemporaryDirectory() as d:
            job = _job(Path(d), stage_ok=False,
                       rule="tag.a.comics-chapters__item@href",
                       prompt="a .comics-chapters__item")
            cands = distill([job])
        self.assertEqual(cands, [], "引擎没通过的段不产出经验")

    def test_no_marker_in_prompt_is_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            job = _job(Path(d), stage_ok=True,
                       rule="tag.a.ghost__item@href",
                       prompt="大纲里没有这个 class")
            cands = distill([job])
        self.assertEqual(cands, [], "大纲里没出现的 class 不算形态标记")
        self.assertEqual(getattr(distill, "last_skipped", 0), 1)


if __name__ == "__main__":
    unittest.main()
