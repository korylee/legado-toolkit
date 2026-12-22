# -*- coding: utf-8 -*-
"""任务明细接口的稳定形状。"""

import json
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from backend.api.jobs import _job_detail, _job_row
from backend.jobs import jvm_debug_job, run_events


class JobDetailShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        """调试的步骤条是按**运行目录里的事件账本**现算的，而那个目录按任务号现算在
        ``data_dir()`` 下：不打到临时盘，读的就是真库那份。"""
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="job_detail_"))
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        patch = mock.patch.object(jvm_debug_job, "data_dir", lambda: self.tmp / "data")
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def _job(result):
        return {
            "id": "j1", "kind": "check", "status": "done",
            "progress": 2, "total": 2,
            "created_at": "2026-09-23 10:00:00",
            "updated_at": "2026-09-23 10:00:02",
            "result_json": json.dumps(result, ensure_ascii=False),
        }

    def _write_debug_events(self, job_id: str, *texts) -> None:
        run_dir = jvm_debug_job.run_dir_of(job_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        with (run_dir / run_events.EVENTS_NAME).open("a", encoding="utf-8") as f:
            for text in texts:
                f.write(json.dumps({"kind": "debug", "t": 0.1, "text": text},
                                   ensure_ascii=False) + "\n")

    @staticmethod
    def _debug_job(job_id: str, **over) -> dict:
        return {
            "id": job_id, "kind": "jvm_debug", "status": "running",
            "payload": json.dumps({
                "target": "search", "query": "斗破苍穹",
                "key_override": False,
                "source": {"bookSourceUrl": "https://www.52shuku.net/"},
            }, ensure_ascii=False),
            "result_json": "",
            **over,
        }

    def test_repair_detail_projects_subject_stage_and_debug_job(self):
        job = {
            **self._job({}),
            "kind": "repair",
            "payload": json.dumps({"stage": "toc", "debug_job_id": "dbg1"},
                                  ensure_ascii=False),
        }
        detail = _job_detail(job)
        self.assertEqual(detail["subject_stage"], "toc")
        self.assertEqual(detail["subject_debug_job_id"], "dbg1")

    def test_jvm_debug_detail_projects_persisted_run_input_only(self):
        job = {
            **self._job({}),
            "kind": "jvm_debug",
            "payload": json.dumps({
                "target": "toc", "query": "++https://a.example/t",
                "key_override": False,
                "source": {"bookSourceUrl": "https://a.example"},
                "cookie": "secret-cookie",
            }, ensure_ascii=False),
        }
        detail = _job_detail(job)
        self.assertEqual(detail["debug_input"], {
            "available": True, "target": "toc",
            "query": "++https://a.example/t",
            # 这次没走代理（payload 里没有 proxy）：明细据此不挂「系统代理」标签
            "proxy": False,
        })
        self.assertNotIn("payload", detail)
        self.assertNotIn("cookie", detail)
        self.assertNotIn("source", detail)

    def test_jvm_debug_manual_key_is_projected_as_custom_input(self):
        job = {
            **self._job({}),
            "kind": "jvm_debug",
            "payload": json.dumps({
                "target": "search", "query": "unused",
                "key_override": True, "key": "++https://a.example/t",
            }, ensure_ascii=False),
        }
        detail = _job_detail(job)
        self.assertEqual(detail["debug_input"]["target"], "custom_key")
        self.assertEqual(detail["debug_input"]["query"], "++https://a.example/t")

    def test_old_jvm_debug_job_reports_run_input_unavailable(self):
        detail = _job_detail({**self._job({}), "kind": "jvm_debug"})
        self.assertEqual(detail["debug_input"], {"available": False})

    def test_jvm_debug_detail_projects_steps_and_raw_source_url(self):
        """步骤条在**跑的时候就要有**（``result_json`` 还没写），所以它是拿运行目录里
        的引擎原文现算的，且只投影四键——``values`` / ``matched_html`` 那些页面材料
        不该每开一次详情就整包传一遍。"""
        self._write_debug_events(
            "j1",
            "[00:00.020] ⇒开始搜索关键字:斗破苍穹",
            "[00:10.163] ︽搜索页解析完成",
            "[00:12.781] io.legado.app.exception.ContentEmptyException: 内容为空",
        )
        detail = _job_detail(self._debug_job("j1"))
        self.assertEqual(detail["source_url_raw"], "https://www.52shuku.net/")
        self.assertEqual(detail["steps"], [
            {"name": "search", "verdict": "fail", "has_notes": False,
             "reason": "io.legado.app.exception.ContentEmptyException: 内容为空"},
        ])

    def test_debug_steps_are_empty_without_a_run_dir(self):
        """任务行比运行目录活得久（清场 / TTL）：没有目录就是空数组，不许把明细接口带崩。"""
        detail = _job_detail(self._debug_job("gone"))
        self.assertEqual(detail["steps"], [])
        self.assertEqual(detail["source_url_raw"], "https://www.52shuku.net/")

    def test_check_result_is_reduced_to_summary(self):
        detail = _job_detail(self._job({
            "checked": 2, "cached": 1, "fetched": 1,
            "save_failures": 1,
            "transitions": {
                "first_checked": 1,
                "changed": {"dead": 2},
                "changed_items": [{"url": "https://a.example", "from": "ok", "to": "dead"}],
            },
            "execution_mode": "daemon",
            "execution_note": "单条校验复用常驻 Validate JVM",
            "items": [{"url": "https://a.example"}],
        }))
        self.assertEqual(detail["id"], "j1")
        self.assertEqual(detail["summary"]["checked"], 2)
        self.assertEqual(detail["summary"]["changed_total"], 2)
        self.assertEqual(len(detail["summary"]["changed_items"]), 1)
        self.assertEqual(detail["execution_mode"], "daemon")
        self.assertIn("常驻 Validate JVM", detail["execution_note"])
        self.assertIsNone(detail["result"])

    def test_jvm_batch_exposes_bounded_chunk_reports(self):
        long_stderr = "x" * 4100
        result = {
            "checked": 2, "cached": 0, "fetched": 2,
            "skipped_rule_incomplete": 3,
            "chunk_reports": [
                {"index": 0, "ok": True, "count": 2,
                 "execution_mode": "daemon", "cost_sec": 12.5},
                {"index": 1, "ok": False, "exit": 1,
                 "execution_mode": "gradle", "cost_sec": 8.0,
                 "daemon_failure": "daemon 探测未通过",
                 "reason": "Gradle 失败",
                 "gradle": {"exit": 1, "stderr": long_stderr,
                            "stdout": "build output"}},
            ],
            "items": [{"url": "https://a.example"}],
            "daemon_prepare": {"outcome": "started", "reason": ""},
        }
        detail = _job_detail({**self._job(result), "kind": "jvm_run"})

        self.assertIsNone(detail["result"])
        self.assertEqual(detail["chunk_report_total"], 2)
        self.assertEqual(detail["skipped_rule_incomplete"], 3)
        self.assertFalse(detail["chunk_reports_truncated"])
        self.assertEqual(len(detail["chunk_reports"]), 2)
        self.assertEqual(detail["chunk_reports"][0]["execution_mode"], "daemon")
        self.assertEqual(detail["daemon_prepare"]["outcome"], "started")
        failed = detail["chunk_reports"][1]
        self.assertEqual(failed["daemon_failure"], "daemon 探测未通过")
        self.assertEqual(failed["gradle"]["stdout"], "build output")
        self.assertLessEqual(len(failed["gradle"]["stderr"]), 4001)
        self.assertTrue(failed["gradle"]["stderr"].endswith("x" * 100))

    def test_jvm_batch_chunk_report_count_is_bounded(self):
        result = {"checked": 0, "chunk_reports": [{"index": i} for i in range(251)]}
        detail = _job_detail({**self._job(result), "kind": "jvm_run"})

        self.assertEqual(len(detail["chunk_reports"]), 250)
        self.assertEqual(detail["chunk_report_total"], 251)
        self.assertTrue(detail["chunk_reports_truncated"])

    def test_jvm_batch_resumed_chunk_is_projected(self):
        """恢复块必须带 resumed 标记——没有它，前端会把「上次已完成、本次未重跑」
        说成一次真实的 daemon 执行。"""
        result = {"checked": 0, "cached": 0, "fetched": 0,
                  "chunk_reports": [{"index": 0, "ok": True, "count": 2,
                                     "resumed": True}]}
        detail = _job_detail({**self._job(result), "kind": "jvm_run"})
        self.assertTrue(detail["chunk_reports"][0]["resumed"])

    def test_long_reason_keeps_head_not_tail(self):
        """原因/定性类的要点在开头：保尾会把「daemon 返回 code=2：」这类
        定性切掉，只剩日志尾巴。"""
        long_reason = "daemon 返回 code=2：" + "y" * 1300
        result = {"checked": 0, "cached": 0, "fetched": 0,
                  "chunk_reports": [{"index": 0, "ok": False,
                                     "reason": long_reason}]}
        detail = _job_detail({**self._job(result), "kind": "jvm_run"})
        got = detail["chunk_reports"][0]["reason"]
        self.assertTrue(got.startswith("daemon 返回 code=2："))
        self.assertLessEqual(len(got), 1201)

    def test_aborted_batch_reason_reaches_error(self):
        """中止批的原因写在 ``reason``：只读 ``error`` 时，界面只剩「已完成 + 空原因」，
        而同一个任务已经停在一半（批量校验中止不再启动余下块）。"""
        detail = _job_detail({**self._job({
            "ok": False, "checked": 0,
            "reason": "第 34/132 块失败：没有产出结果文件",
        }), "kind": "jvm_run"})
        self.assertIn("第 34/132 块失败", detail["error"])

    def test_light_row_carries_abort_reason(self):
        """列表行也要说得出一批为什么停在一半：``error`` 空而 ``reason`` 有值时取后者，
        且只在 ``ok`` 明确为假时取（SQLite 的 ``json_extract`` 把 false 给成 0）。"""
        self.assertIn("第 1/99 块失败", _job_row({
            "id": "j1", "kind": "jvm_run", "status": "done", "result_ok_flag": 0,
            "result_reason": "第 1/99 块失败：没有产出结果文件"})["error"])
        self.assertEqual("", _job_row({
            "id": "j2", "kind": "jvm_run", "result_ok_flag": 1,
            "result_reason": "块间交还调度权"})["error"])
        # 结果里没有 ok 这根轴：不猜，宁可不说
        self.assertEqual("", _job_row({
            "id": "j3", "result_reason": "过程说明"})["error"])

    def test_successful_result_reason_is_not_an_error(self):
        """成功结果里的 ``reason`` 只是过程说明，不许被当成失败原因画出来。"""
        detail = _job_detail(self._job({"ok": True, "reason": "块间交还调度权"}))
        self.assertEqual("", detail["error"])

    def test_check_result_raw_is_opt_in(self):
        """校验结果默认只给摘要；``raw=True`` 才给原始体（列表页要 items 回填）。"""
        result = {"checked": 2, "cached": 0, "fetched": 2,
                  "items": [{"url": "https://a.example"}],
                  "transitions": {"changed": {}}}
        job = self._job(result)
        self.assertIsNone(_job_detail(job)["result"])
        raw = _job_detail(job, raw=True)["result"]
        self.assertEqual(raw["items"], [{"url": "https://a.example"}])

    def test_other_job_keeps_structured_result(self):
        result = {"source_url": "https://a.example", "saved": True}
        detail = _job_detail({**self._job(result), "kind": "add"})
        self.assertIsNone(detail["summary"])
        self.assertEqual(detail["result"], result)

    def test_invalid_result_keeps_reason(self):
        detail = _job_detail({**self._job({}), "result_json": "not-json"})
        self.assertIn("不是有效 JSON", detail["error"])
        self.assertIsNone(detail["summary"])
        self.assertIsNone(detail["result"])


if __name__ == "__main__":
    unittest.main()
