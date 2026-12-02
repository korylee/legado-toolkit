# -*- coding: utf-8 -*-
"""access facts come from attempts; a failed direct pass gets one proxy retry."""
import json
import os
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
    def test_transport_failure_is_retried_once_via_proxy(self):
        tmp = Path(tempfile.mkdtemp())
        source_file = tmp / "sources.json"
        source_file.write_text(json.dumps([
            {"bookSourceUrl": "https://example.com", "bookSourceName": "甲"}],
            ensure_ascii=False), encoding="utf-8")
        args = tmp / "args.properties"
        args.write_text("file=%s\nkeyword=k\nout=%s\ntimeout=30\nconcurrency=1\ndepth=search\n"
                        % (source_file.as_posix(), (tmp / "results.jsonl").as_posix()),
                        encoding="utf-8")
        rows = [{"url": "https://example.com", "state": "error",
                 "error": "SSLHandshakeException"}]

        def fake_run(*, args_path=None, runtime=None):
            Path(args_path).with_name("results_pass2.jsonl").write_text(
                json.dumps({"url": "https://example.com", "state": "ok"}) + "\n",
                encoding="utf-8")
            return {"exit": 0}

        with mock.patch.object(jvm_exec, "_write_args", lambda *a, **k: None), \
                mock.patch.object(jvm_exec, "_run_gradle", side_effect=fake_run), \
                mock.patch("core.proxy_policy.resolve_proxy", return_value="http://127.0.0.1:7890"), \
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


if __name__ == "__main__":
    unittest.main()
