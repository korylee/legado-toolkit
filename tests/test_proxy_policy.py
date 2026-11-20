# -*- coding: utf-8 -*-
"""按源选代理的判据（`core.proxy_policy` + `engine_proxy` 的接线）。"""
import unittest
from unittest import mock

from core.proxy_policy import (needs_proxy, proxy_for_source, transport_failure)

GFW_GROUP = "📖小说,🌐需翻墙"
OK_GROUP = "📖小说,✅★★★☆☆"


class NeedsProxyTests(unittest.TestCase):

    def test_reads_group_health_not_layer(self):
        self.assertTrue(needs_proxy({"bookSourceGroup": GFW_GROUP}))
        self.assertTrue(needs_proxy({"group_name": "📖小说,被墙"}))
        self.assertFalse(needs_proxy({"bookSourceGroup": OK_GROUP}))
        self.assertFalse(needs_proxy({"bookSourceGroup": "📖小说,失效"}))
        self.assertFalse(needs_proxy({"bookSourceGroup": ""}))
        self.assertFalse(needs_proxy(None))


class ProxyForSourceTests(unittest.TestCase):

    def _run(self, source, *, proxy="http://127.0.0.1:7890", reachable=True,
             payload=""):
        with mock.patch("core.proxy_policy.resolve_proxy", return_value=proxy), \
             mock.patch("core.proxy_policy.proxy_reachable", return_value=reachable):
            return proxy_for_source(source, payload)

    def test_explicit_payload_wins(self):
        """显式载荷优先——调用点给了值就听它（任务行里存的就是那一刻的设置）。"""
        self.assertEqual(self._run({"bookSourceGroup": GFW_GROUP}, payload="http://x:1"),
                         "http://x:1")

    def test_gfw_source_uses_reachable_proxy(self):
        self.assertEqual(self._run({"bookSourceGroup": GFW_GROUP}),
                         "http://127.0.0.1:7890")

    def test_gfw_source_goes_direct_when_proxy_down(self):
        """代理是死端口时**退回直连**，而不是拿死端口把请求全打飞（实测踩过）。"""
        self.assertEqual(self._run({"bookSourceGroup": GFW_GROUP}, reachable=False), "")

    def test_healthy_source_goes_direct(self):
        """直连可达的源不该被代理带着跑——那正是「浏览器正常、生成链全失败」。"""
        self.assertEqual(self._run({"bookSourceGroup": OK_GROUP}), "")

    def test_unknown_source_goes_direct(self):
        """新源还没有健康：判据不足就直连，失败时由 `_debug_once` 拿代理再试一次。"""
        self.assertEqual(self._run({"bookSourceGroup": ""}), "")

    def test_no_proxy_configured(self):
        self.assertEqual(self._run({"bookSourceGroup": GFW_GROUP}, proxy=""), "")


class TransportFailureTests(unittest.TestCase):

    def test_transport_failures_match(self):
        for msg in ("java.net.ConnectException: Failed to connect to /127.0.0.1:7890",
                    "SSLHandshakeException: ...", "SocketTimeoutException: timeout",
                    "UnknownHostException: dns"):
            self.assertTrue(transport_failure(msg), msg)

    def test_rule_and_content_failures_do_not(self):
        for msg in ("正文提取为空", "解析结果为空", "容器选到了导航栏", "", None):
            self.assertFalse(transport_failure(msg), msg)


if __name__ == "__main__":
    unittest.main()