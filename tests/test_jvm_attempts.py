# -*- coding: utf-8 -*-
"""access facts come from attempts; a failed direct pass gets one proxy retry."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.jobs import jvm_exec
from core.jvm_health import access_facts, checks_row


class ChecksAttemptTests(unittest.TestCase):
    def test_attempts_are_source_of_access_facts(self):
        row = checks_row({"url": "https://example.com", "state": "ok",
                          "attempts": [{"route": "direct", "result": "transport_error"},
                                       {"route": "proxy", "result": "ok"}]}, batch="b")
        facts = access_facts(row["attempts"])
        self.assertEqual(facts["route"], "proxy")
        self.assertEqual(facts["proxy_required"], 1)
        self.assertEqual(len(row["attempts"]), 2)

    def test_health_alone_does_not_create_proxy_fact(self):
        row = checks_row({"url": "https://example.com", "state": "error",
                          "root_kind": "tls", "reason": "SSLHandshakeException"}, batch="b")
        self.assertEqual(row["health"], "pending")
        self.assertEqual(row["attempts"], [])


class ProxyRetryTests(unittest.TestCase):
    def _fixture(self, header=""):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        source_file = tmp / "sources.json"
        source_file.write_text(json.dumps([
            {"bookSourceUrl": "https://example.com", "bookSourceName": "甲",
             "header": header}], ensure_ascii=False), encoding="utf-8")
        args = tmp / "args.properties"
        args.write_text("file=%s\nkeyword=k\nout=%s\ntimeout=30\nconcurrency=1\ndepth=search\n"
                        % (source_file.as_posix(), (tmp / "results.jsonl").as_posix()),
                        encoding="utf-8")
        return source_file, args

    @staticmethod
    def _pass2_writer(calls):
        def fake_run(*, args_path=None, runtime=None):
            calls.append(args_path)
            Path(args_path).with_name("results_pass2.jsonl").write_text(
                json.dumps({"url": "https://example.com", "state": "ok"}) + "\n",
                encoding="utf-8")
            return {"exit": 0}
        return fake_run

    def test_transport_failure_is_retried_once_via_proxy(self):
        source_file, args = self._fixture()
        rows = [{"url": "https://example.com", "state": "error",
                 "error": "SSLHandshakeException"}]
        calls = []

        with mock.patch.object(jvm_exec, "_write_args", lambda *a, **k: None), \
                mock.patch.object(jvm_exec, "_run_gradle",
                                  side_effect=self._pass2_writer(calls)), \
                mock.patch("core.proxy_policy.proxy_mode", return_value="auto"), \
                mock.patch("core.proxy_policy.resolve_proxy",
                           return_value="http://127.0.0.1:7890"), \
                mock.patch("core.proxy_policy.proxy_reachable", return_value=True):
            merged = jvm_exec.finalize_rows(
                rows, source_file=str(source_file), args_path=args, runtime={},
                runtime_fingerprint="")

        self.assertEqual(len(merged), 1)
        facts = access_facts(merged[0]["attempts"])
        self.assertEqual(facts["route"], "proxy")
        self.assertEqual(facts["proxy_required"], 1)
        self.assertEqual([a["route"] for a in merged[0]["attempts"]],
                         ["direct", "proxy"])

    def test_proxy_mode_off_skips_the_retry(self):
        source_file, args = self._fixture()
        rows = [{"url": "https://example.com", "state": "error",
                 "error": "SSLHandshakeException"}]
        calls = []

        with mock.patch.object(jvm_exec, "_write_args", lambda *a, **k: None), \
                mock.patch.object(jvm_exec, "_run_gradle",
                                  side_effect=self._pass2_writer(calls)), \
                mock.patch("core.proxy_policy.proxy_mode", return_value="off"), \
                mock.patch("core.proxy_policy.resolve_proxy",
                           return_value="http://127.0.0.1:7890"), \
                mock.patch("core.proxy_policy.proxy_reachable", return_value=True):
            merged = jvm_exec.finalize_rows(
                rows, source_file=str(source_file), args_path=args, runtime={},
                runtime_fingerprint="")

        self.assertEqual(calls, [], "用户关掉代理后，重试也不能偷偷用")
        self.assertEqual([a["route"] for a in merged[0]["attempts"]], ["direct"])

    def test_route_is_judged_by_the_proxy_key_not_by_text(self):
        # 普通头的值里出现 "proxy" 不算走代理；脚本 header 注入不进去，重跑仍是直连。
        source_file, args = self._fixture(header='{"X-Note": "proxy"}')
        rows = [{"url": "https://example.com", "state": "error", "error": "no_result"}]
        merged = jvm_exec.finalize_rows(
            rows, source_file=str(source_file), args_path=args, runtime={},
            runtime_fingerprint="")
        self.assertEqual(merged[0]["route"], "direct")

        # 行式 header 里写 proxy 也不会生效：App 的 getHeaderMap() 只认 JSON。
        source_file, args = self._fixture(header="proxy: http://127.0.0.1:7890")
        merged = jvm_exec.finalize_rows(
            rows, source_file=str(source_file), args_path=args, runtime={},
            runtime_fingerprint="")
        self.assertEqual(merged[0]["route"], "direct")

        source_file, args = self._fixture(header="@js:return result")
        rows = [{"url": "https://example.com", "state": "error",
                 "error": "SSLHandshakeException"}]
        calls = []
        with mock.patch.object(jvm_exec, "_write_args", lambda *a, **k: None), \
                mock.patch.object(jvm_exec, "_run_gradle",
                                  side_effect=self._pass2_writer(calls)), \
                mock.patch("core.proxy_policy.proxy_mode", return_value="auto"), \
                mock.patch("core.proxy_policy.resolve_proxy",
                           return_value="http://127.0.0.1:7890"), \
                mock.patch("core.proxy_policy.proxy_reachable", return_value=True):
            merged = jvm_exec.finalize_rows(
                rows, source_file=str(source_file), args_path=args, runtime={},
                runtime_fingerprint="")
        self.assertEqual(calls, [], "脚本 header 注入不了代理，不该进重跑子集")
        self.assertEqual(merged[0]["route"], "direct")
        self.assertEqual([a["route"] for a in merged[0]["attempts"]], ["direct"])


if __name__ == "__main__":
    unittest.main()
