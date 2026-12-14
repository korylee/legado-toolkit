# -*- coding: utf-8 -*-
"""运行观测帧（backend/api/job_timeline）：增量游标、失败清单、终态读法。"""
from __future__ import annotations

import json
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException

from backend.api import job_timeline
from backend.jobs import jvm_debug_job, run_events
from core.store import Store


class JobTimelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="job_timeline_"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.db = str(self.tmp / "sources.sqlite3")
        self.run_dir = self.tmp / "runs" / "batch-x"
        self.run_dir.mkdir(parents=True)

    def _store_with_job(self, job_id="j1", kind="jvm_run", status="running",
                        result=None, with_run_dir=True):
        with Store(self.db) as st:
            payload = {"manifest": {"run_dir": str(self.run_dir)}} if with_run_dir else {}
            st.create_job(job_id, kind, payload=payload)
            st.update_job(job_id, status=status, result=result or {})
        return Store(self.db)

    def _append_events(self, *events) -> None:
        with (self.run_dir / run_events.EVENTS_NAME).open("a", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    def _append_failures(self, *rows) -> None:
        with (self.run_dir / run_events.FAILURES_NAME).open("a", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_state_events_incremental_cursor(self) -> None:
        self._append_events(
            {"entity": "job", "to": "running", "data": {"chunks": 2}},
            {"entity": "chunk", "to": "running", "data": {"index": 0}},
            {"entity": "chunk", "to": "done", "data": {"index": 0, "count": 2}})
        st = self._store_with_job()
        full = job_timeline.run_frame(st, "j1", 0, 0)
        self.assertEqual([e["seq"] for e in full["events"]], [1, 2, 3])
        self.assertEqual(full["cursor"], 3)
        inc = job_timeline.run_frame(st, "j1", 2, 0)
        self.assertEqual([e["seq"] for e in inc["events"]], [3])

    def test_debug_state_line_carries_tone(self) -> None:
        records = [
            {"entity": "debug", "to": "line", "data": {"t": 0.02, "text": "[00:00.020] 开始搜索"}},
            {"entity": "debug", "to": "line", "data": {"t": 12.78, "text": "[00:12.781] io.legado.app.exception.ContentEmptyException: 内容为空"}},
        ]
        with mock.patch.object(jvm_debug_job, "data_dir", lambda: self.tmp / "data"):
            run_dir = jvm_debug_job.run_dir_of("d1")
            run_dir.mkdir(parents=True, exist_ok=True)
            with (run_dir / run_events.EVENTS_NAME).open("a", encoding="utf-8") as f:
                for ev in records:
                    f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            with Store(self.db) as st:
                st.create_job("d1", "jvm_debug", payload={})
                st.update_job("d1", status="running")
                got = job_timeline.run_frame(st, "d1", 0, 0)["events"]
        self.assertEqual([e["data"].get("tone") for e in got], ["info", "error"])

    def test_broken_line_keeps_slot(self) -> None:
        path = self.run_dir / run_events.EVENTS_NAME
        path.write_text(json.dumps({"entity": "job", "to": "running"}) + "\n"
                        + "not-json{{{\n"
                        + json.dumps({"entity": "job", "to": "done"}), encoding="utf-8")
        st = self._store_with_job()
        got = job_timeline.run_frame(st, "j1", 0, 0)
        self.assertEqual([e["seq"] for e in got["events"]], [1, 3])
        self.assertEqual(got["cursor"], 3)

    def test_large_event_file_pages_without_skipping(self) -> None:
        self._append_events(*({"entity": "stage", "to": "running", "data": {"i": i}}
                              for i in range(600)))
        st = self._store_with_job()
        with mock.patch.object(job_timeline, "_EVENT_PAGE_CAP", 500):
            first = job_timeline.run_frame(st, "j1", 0, 0)
            second = job_timeline.run_frame(st, "j1", first["cursor"], 0)
        self.assertEqual(len(first["events"]), 500)
        self.assertEqual(len(second["events"]), 100)
        self.assertEqual(second["cursor"], 600)

    def test_failures_are_read_from_run_dir(self) -> None:
        self._append_failures(
            {"url": "https://b.com", "name": "乙", "state": "no_result",
             "reason": "搜索为空", "stage": "search", "chunk": "chunk-01"})
        st = self._store_with_job()
        got = job_timeline.run_frame(st, "j1", 0, 0)
        self.assertEqual(got["failures"]["total"], 1)
        self.assertEqual(got["failures"]["items"][0]["chunk"], "chunk-01")

    def test_failures_cap_keeps_exact_total(self) -> None:
        self._append_failures(*({"url": "https://x.com", "state": "error"} for _ in range(3)))
        st = self._store_with_job()
        with mock.patch.object(job_timeline, "_FAILURES_CAP", 2):
            got = job_timeline.run_frame(st, "j1", 0, 0)
        self.assertEqual(got["failures"]["total"], 3)
        self.assertEqual(len(got["failures"]["items"]), 2)
        self.assertTrue(got["failures"]["truncated"])

    def test_terminal_reads_same_run_dir_accounts(self) -> None:
        self._append_events({"entity": "job", "to": "running"},
                            {"entity": "job", "to": "done", "data": {"count": 6}})
        st = self._store_with_job(status="done", result={
            "count": 6, "dist": {"ok": 3, "no_result": 2, "error": 1},
            "events": [{"kind": "只在 result_json 里的旧事件"}],
        })
        got = job_timeline.run_frame(st, "j1", 0, 0)
        self.assertTrue(got["done"])
        self.assertTrue(got["ledger"])
        self.assertEqual([(e["entity"], e["to"]) for e in got["events"]],
                         [("job", "running"), ("job", "done")])

    def test_non_jvm_run_reports_real_status(self) -> None:
        st = self._store_with_job(kind="add", status="running", with_run_dir=False)
        self.assertFalse(job_timeline.run_frame(st, "j1", 0, 0)["done"])
        done = job_timeline.run_frame(
            self._store_with_job("j2", kind="add", status="done", with_run_dir=False),
            "j2", 0, 0)
        self.assertTrue(done["done"])
        # 没有账本只给终态：不从 result_json 重建过程（旧任务的键语义也变过）
        self.assertFalse(done["ledger"])
        self.assertEqual(done["failures"]["items"], [])

    def test_missing_run_dir_is_tolerated(self) -> None:
        st = self._store_with_job()
        shutil.rmtree(str(self.run_dir))
        got = job_timeline.run_frame(st, "j1", 0, 0)
        self.assertEqual(got["events"], [])
        self.assertFalse(got["done"])

    def test_missing_job_is_404(self) -> None:
        with Store(self.db) as st, self.assertRaises(HTTPException) as ctx:
            job_timeline.run_frame(st, "nope", 0, 0)
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
