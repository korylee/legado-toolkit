# -*- coding: utf-8 -*-
"""本机引擎结论 → checks 口径（core/jvm_health）：失败分因、五档、谁判的。

用例里的异常串**全是从真库抄的**（`meta` 表 `jvm_check:` 的 `reason` / `root`）。
手编的串测不出「顺序判错」这一类错——`Socket closed` 与 `Connection reset` 只差
一个词，而一个该落「待验证」、一个该落「需翻墙」；`NoDefinitionFoundException`
的栈里还带着 `Socket…` 字样。

守的是三条边界（为什么这么定写在 `core/jvm_health`）：

1. 失败分因，但**不把「这次没验成」判成「源坏了」**（传输层一律保守）
2. **DNS 要交叉验证**：两个公共 DNS 都说不存在才判死（probe 注入，测试不联网）
3. **引擎自身没跑成**（Koin / OOM）单列：档位只能是「待验证」，且要说清不是源的问题
"""
from __future__ import annotations

import json
import os
import shutil
import unittest
import uuid

from core import dns_check, jvm_health as H
from core.models import Engine, Health
from core.store import Store

_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
os.makedirs(_ROOT, exist_ok=True)

#: 真库抄来的异常串（`SELECT value FROM meta WHERE key LIKE 'jvm_check:%'`）
REAL_REASONS = [
    ("SocketException: Connection reset", H.CAUSE_RESET),
    ("StreamResetException: stream was reset: PROTOCOL_ERROR", H.CAUSE_RESET),
    ("SocketException: Socket closed", H.CAUSE_OTHER),
    ("SocketTimeoutException: Connect timed out", H.CAUSE_TIMEOUT),
    ("InterruptedIOException: timeout", H.CAUSE_TIMEOUT),
    ("TimeoutCancellationException: Timed out waiting for 25000 ms", H.CAUSE_TIMEOUT),
    ("SSLException: Unable to parse TLS packet header", H.CAUSE_TLS),
    ("SSLHandshakeException: Read error: ssl=00000223B9686408: Failure in SSL library",
     H.CAUSE_TLS),
    ("NoStackTraceException: 搜索url不能为空", H.CAUSE_RULE),
    # 源要人机校验、本机过不去（2026-10-09 真库那条：Rhino 把它包成 ScriptException，
    # 消息里同时有 ScriptException 与我们的类名 → 必须判 browser，不能落到 rule）
    ("ScriptException: org.mozilla.javascript.WrappedException: Wrapped "
     "io.legado.app.service.BrowserRequiredException: 本机引擎要过该源的人机校验但没成功",
     H.CAUSE_BROWSER),
    ('ScriptException: org.mozilla.javascript.EcmaError: TypeError: Cannot read property "1" from null',
     H.CAUSE_RULE),
    ("PathNotFoundException: Expected to find an object with property ['data']", H.CAUSE_RULE),
    ("IllegalArgumentException: json string can not be null or empty", H.CAUSE_RULE),
    ("OutOfMemoryError: Java heap space", H.CAUSE_SELF),
    ("NoDefinitionFoundException: No definition found for type "
     "'io.legado.app.domain.gateway.OtherSettingsGateway' on scope '['_root_']'", H.CAUSE_SELF),
    # 兜底：连接被拒**不是**「确认不可达」的证据（本地口径也是保守的——一次失败
    # 可能只是本机网络抖），所以它落 other → 待验证，不是已失效
    ("ConnectException: Connection refused: getsockopt", H.CAUSE_OTHER),
]


class CauseTests(unittest.TestCase):
    def test_real_reason_strings(self) -> None:
        for reason, want in REAL_REASONS:
            with self.subTest(reason=reason[:40]):
                self.assertEqual(H.classify_cause({"reason": reason}), want)

    def test_root_and_stack_are_searched_too(self) -> None:
        """`reason` 只留了外层，根因与栈在另外两个字段里。"""
        row = {"reason": "ScriptException: WrappedException: Wrapped java.lang.Exception",
               "root": "NoDefinitionFoundException: No definition found for type 'x'"}
        self.assertEqual(H.classify_cause(row), H.CAUSE_SELF)

    def test_unknown_text_is_not_guessed(self) -> None:
        self.assertEqual(H.classify_cause({"reason": "奇怪的一句话"}), "")

    def test_root_kind_takes_precedence_over_string_matching(self) -> None:
        """Kotlin 按类型判的码优先——消息里再带别的特征词也不改判。"""
        row = {"root_kind": "dns", "reason": "ScriptException: 混进来的字样"}
        self.assertEqual(H.classify_cause(row), H.CAUSE_DNS)

    def test_other_and_unknown_kinds_fall_back_to_string_matching(self) -> None:
        """other = Kotlin 类型/消息都定不了，字符串匹配知道得更多，不短路；
        未知码（Kotlin 先加了、Python 还没跟）同样落回原文——码表漂移不许变成错判。"""
        self.assertEqual(
            H.classify_cause({"root_kind": "other",
                              "reason": "NoStackTraceException: 搜索url不能为空"}),
            H.CAUSE_RULE)
        self.assertEqual(
            H.classify_cause({"root_kind": "future_kind",
                              "reason": "SocketException: Connection reset"}),
            H.CAUSE_RESET)

    def test_kind_table_covers_every_kind_kotlin_may_send(self) -> None:
        """码表外的已知码不许静默落空——落空会走字符串匹配，那是兜底不是契约。"""
        self.assertEqual(
            H.classify_cause({"root_kind": "connect",
                              "reason": "不存在特征词的一句话"}),
            H.CAUSE_OTHER)


class HealthTests(unittest.TestCase):
    def _h(self, **row):
        return H.health_for(row)[0]

    def test_states_that_speak_for_themselves(self) -> None:
        self.assertEqual(self._h(state="ok"), Health.OK)
        self.assertEqual(self._h(state="login_wall"), Health.PENDING)
        for state in ("no_result", "timeout", "empty_js_shell", "invalid", "unstable"):
            self.assertEqual(self._h(state=state), Health.PENDING)

    def test_human_check_is_pending_not_dead_and_says_next_step(self) -> None:
        """反爬/验证页：不下「源坏了」断言（临时门，过了就好），判词指向人工过验证。

        与 login_wall 的差别：登录态我们能预热（profile cookie），人机验证**只有人**能过
        ——所以它不是 AUTH 的「补登录态」，而是「先人工过一次验证再复测」。
        """
        health, note = H.health_for({
            "state": "human_check",
            "reason": "搜索为空，搜索页是反爬/验证页（出现「cf-challenge」）→ 本机过不去，需人工过一次验证",
        })
        self.assertEqual(health, Health.PENDING)
        self.assertIn("人工", note)
        self.assertIn("本机过不去", note)

    def test_ok_row_reason_surfaces_the_exemption_note(self) -> None:
        """ok 行的 reason 放行：豁免这类「通过但要说清怎么来的」的说明写在 ok 行
        reason 里，压掉它「豁免不是验证」就到不了用户眼前（AGENTS #4：原因被上层压掉）。"""
        health, note = H.health_for({
            "state": "ok",
            "reason": "正文规则为空；Legado 回退为使用章节链接本身，未验证取值",
        })
        self.assertEqual(health, Health.OK)
        self.assertIn("未验证取值", note)

    def test_transport_causes_follow_the_local_table(self) -> None:
        self.assertEqual(self._h(state="error", reason="SocketException: Connection reset"),
                         Health.PENDING)
        self.assertEqual(self._h(state="error", reason="SSLException: Unable to parse TLS packet header"),
                         Health.PENDING)
        # 证书不被信任**不再单独成档**（2026-09-20 撤）：落「待验证」，原因写进
        # error（App 引擎侧本来就产不出它——要么直接通过，要么报 TLS 阻断）
        cert_row = {"state": "error",
                    "reason": "CertificateException: PKIX path building failed"}
        self.assertEqual(self._h(**cert_row), Health.PENDING)
        self.assertIn("证书", H.health_for(cert_row)[1])
        # 其余传输层失败一律「待验证」——**方向必须是保守的**
        for reason in ("SocketTimeoutException: Connect timed out",
                       "ConnectException: Connection refused: getsockopt",
                       "SocketException: Socket closed"):
            self.assertEqual(self._h(state="error", reason=reason), Health.PENDING, reason)

    def test_engine_self_failure_is_not_the_source_s_fault(self) -> None:
        row = {"state": "error",
               "reason": "NoDefinitionFoundException: No definition found for type 'x'"}
        health, note = H.health_for(row)
        self.assertEqual(health, Health.PENDING)
        self.assertIn("不是源的问题", note)
        self.assertIn("本机引擎", note)

    def test_rule_error_says_the_next_step_is_fixing(self) -> None:
        health, note = H.health_for({"state": "error", "reason": "NoStackTraceException: 搜索url不能为空"})
        self.assertEqual(health, Health.PENDING)
        self.assertIn("修", note)

    def test_browser_required_points_at_human_verification(self) -> None:
        """需要人机校验 ≠ 源的规则错：动作是人工完成校验后重测，不是去改规则（实测曾判反）。"""
        health, note = H.health_for({
            "state": "error",
            "reason": "ScriptException: Wrapped io.legado.app.service.BrowserRequiredException: x",
        })
        self.assertEqual(health, Health.PENDING)
        self.assertIn("人工完成校验后重测", note)
        self.assertNotIn("修", note)

    def test_dns_needs_two_agreeing_resolvers(self) -> None:
        row = {"state": "error", "reason": "UnknownHostException: Unable to resolve host"}
        gone = lambda h: (dns_check.GONE, "两个公共 DNS 均应答「域名不存在」")
        polluted = lambda h: (dns_check.POLLUTED, "Cloudflare 能解析到 1.2.3.4")
        unknown = lambda h: (dns_check.UNKNOWN, "公共 DNS 无法核实")
        self.assertEqual(H.health_for(row, host="a.com", probe=gone)[0], Health.DEAD)
        self.assertEqual(H.health_for(row, host="a.com", probe=polluted)[0], Health.PENDING)
        self.assertEqual(H.health_for(row, host="a.com", probe=unknown)[0], Health.PENDING)
        # 没有域名可交叉验证 → 只能维持待复检
        self.assertEqual(H.health_for(row)[0], Health.PENDING)

    def test_probe_is_cached_per_host_in_a_batch(self) -> None:
        calls = []

        def probe(host):
            calls.append(host)
            return (dns_check.GONE, "两个公共 DNS 均应答「域名不存在」")

        rows = [{"url": "https://a.com/1", "state": "error",
                 "reason": "UnknownHostException: x"},
                {"url": "https://a.com/2", "state": "error",
                 "reason": "UnknownHostException: x"}]
        got = H.checks_rows(rows, batch="b", probe=probe)
        self.assertEqual(calls, ["a.com"], "同一主机只交叉验证一次")
        self.assertTrue(all(it["health"] == Health.DEAD for it in got))


class ChecksRowTests(unittest.TestCase):
    def test_ok_row_fields(self) -> None:
        row = {"url": "https://a.com", "state": "ok", "stage": "search",
               "hit": 10, "sample": ["斗破苍穹", "另一本"], "cost_ms": 4174}
        it = H.checks_row(row, batch="b", checked_at="2026-09-20 19:39:23")
        self.assertEqual(it["url"], "https://a.com")
        self.assertEqual(it["health"], Health.OK)
        self.assertEqual(it["engine"], Engine.JVM, "结论要记是谁判的")
        self.assertEqual(it["probe_depth"], 2, "搜索档 = 本地那根深度轴的 2")
        self.assertEqual(it["search_hit"], "斗破苍穹")
        self.assertTrue(it["search_probed"])

    def test_deep_stage_maps_to_the_depth_axis(self) -> None:
        toc = H.checks_row({"url": "https://a.com", "state": "ok", "stage": "toc",
                            "hit": 1, "sample": ["x"], "cost_ms": 900, "toc_count": 856,
                            "toc_complete": True}, batch="b")
        self.assertEqual(toc["probe_depth"], 3)
        self.assertEqual(toc["chapter_count"], 856)
        con = H.checks_row({"url": "https://a.com", "state": "ok", "stage": "content",
                            "hit": 1, "sample": ["x"], "cost_ms": 900, "toc_complete": True,
                            "content_ok": True}, batch="b")
        self.assertEqual(con["probe_depth"], 4)
        self.assertEqual(con["content_ok"], True)
        # 搜索档的行不该声称目录/正文有结论（**没跑** ≠ **跑了没过**）
        search = H.checks_row({"url": "https://a.com", "state": "ok", "stage": "search",
                               "hit": 1, "sample": ["x"], "cost_ms": 900}, batch="b")
        self.assertIsNone(search["toc_complete"])
        self.assertIsNone(search["content_ok"])

    def test_timeout_row_keeps_which_stage_and_which_side(self) -> None:
        """超时结论要留住**哪一段、哪一边断的**（S3-4）。

        判据：`state` / `stage` / `timeout_kind` 原样落库。2026-10-21 实测：库里
        529 条超时结论只剩一句 `error` 文本，分不出搜索段还是正文段、也分不出是我们
        的每源预算用尽还是 App 内部 60s 读超时——而这两种的下一步动作不同。
        """
        it = H.checks_row({"url": "https://a.com", "state": "timeout", "stage": "content",
                           "timeout_kind": "budget", "cost_ms": 25012}, batch="b")
        self.assertEqual(it["state"], "timeout")
        self.assertEqual(it["stage"], "content")
        self.assertEqual(it["timeout_kind"], "budget")
        self.assertEqual(it["probe_depth"], 4, "段→深度轴仍要跟着走")
        app = H.checks_row({"url": "https://a.com", "state": "timeout", "stage": "toc",
                            "timeout_kind": "app", "cost_ms": 60000}, batch="b")
        self.assertEqual(app["timeout_kind"], "app")
        # 认不出的取值**原样透传**：在映射层改写成「未知」等于把「对端换了词表」藏起来
        odd = H.checks_row({"url": "https://a.com", "state": "timeout", "stage": "search",
                            "timeout_kind": "x-future"}, batch="b")
        self.assertEqual(odd["timeout_kind"], "x-future")

    def test_row_without_url_is_skipped(self) -> None:
        self.assertIsNone(H.checks_row({"state": "ok"}, batch="b"))

    def test_incomplete_rule_tag_comes_from_the_current_source_config(self) -> None:
        raw = {"bookSourceUrl": "https://a.com", "ruleToc": {"chapterList": ".x"},
               "ruleContent": {"content": ".c"}}
        it = H.checks_row({"url": "https://a.com", "state": "ok", "stage": "search",
                           "hit": 1, "sample": ["x"], "cost_ms": 1}, batch="b", raw=raw)
        self.assertEqual(it["quality_tags"], ["规则不完整"])


class StoreChecksTests(unittest.TestCase):
    """**让真函数跑起来**：落库那一步不打死结。"""

    def setUp(self) -> None:
        self.root = os.path.join(_ROOT, "tmp_jvm_health_" + uuid.uuid4().hex[:8])
        os.makedirs(self.root)
        self.db = os.path.join(self.root, "sources.sqlite3")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_store_checks_writes_health_and_engine(self) -> None:
        with Store(self.db) as st:
            st.upsert_sources([{"bookSourceUrl": "https://a.com", "bookSourceName": "甲",
                                "bookSourceType": 0, "ruleSearch": {"bookList": ".x"}}])
            n = H.store_checks(
                [{"url": "https://a.com", "state": "error",
                  "reason": "SocketException: Connection reset", "stage": "search"}],
                batch="20260920_000000", store=st)
            self.assertEqual(n, 1)
            got = st.checks_map()["https://a.com"]
        self.assertEqual(got["health"], Health.PENDING)
        self.assertEqual(got["engine"], Engine.JVM)
        self.assertIn("连接被重置", got["error"])
        self.assertEqual(got["v"], H.CACHE_VERSION)


if __name__ == "__main__":
    unittest.main()
