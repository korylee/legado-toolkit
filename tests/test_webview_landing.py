# -*- coding: utf-8 -*-
"""把「这一步要渲染」落成源上的 `webView` 选项，并在**产出那个地址的那一步**复核。

判据与落点都是**上游语法**决定的，不是猜的：
  - 落点六条 = 上游产出 URL 的规则全集（`searchUrl` / `exploreUrl` /
    `ruleSearch.bookUrl` / `ruleBookInfo.tocUrl` / `ruleToc.chapterUrl` /
    `ruleContent.nextContentUrl`）；选项只对「产出的地址会被请求」的规则有意义；
  - 落法按规则**现有形态**分四种：URL 字面量直接接、已带选项的并进那段 JSON、
    取值规则加一段行尾替换、已含 `##` 的把选项并进现有 replacement。

两条最容易写错的都钉在这里：① 追加第二段 `,{...}` 会被上游只取第一段而**静默丢掉**；
② 复核若跑「用地址的那一步」，验的是我们自己喂进去的地址（自问自答）。
"""
from __future__ import annotations

import unittest
from unittest import mock

from backend.jobs.engine_verify import (WebViewOutcome, failed_step_key,
                                        repair_search_encoding, verify_inputs,
                                        verify_option, verify_webview,
                                        webview_verify_key)
from backend.jobs import repair_job
from core.url_rules import URL_RULES, patch_url_rule, resolve_url_rule
from core.request_conditions import apply_request_options


def _src(**toc) -> dict:
    return {"bookSourceUrl": "https://x.com", "bookSourceType": 2,
            "searchUrl": "https://x.com/s?q={{key}}",
            "exploreUrl": "https://x.com/top",
            "ruleSearch": {"bookUrl": "class.a@href"},
            "ruleBookInfo": {"tocUrl": ""},
            "ruleToc": {"chapterList": "class.ch",
                        "chapterUrl": toc.get("chapterUrl", "tag.a@href")}}


class LandingTests(unittest.TestCase):
    def test_landing_table_is_the_url_rules_upstream_produces(self):
        self.assertEqual(sorted(URL_RULES), [
            "bookUrl", "content", "explore", "nextContent", "search", "toc"])

    def test_toc_falls_back_to_the_detail_rule_when_toc_url_is_empty(self):
        """`tocUrl` 为空时目录页就是详情页的产出：挂到一条不存在的规则上等于没做。"""
        self.assertEqual(resolve_url_rule(_src(), "toc").path, "ruleSearch.bookUrl")
        with_url = _src()
        with_url["ruleBookInfo"]["tocUrl"] = "class.toc@href"
        self.assertEqual(resolve_url_rule(with_url, "toc").path, "ruleBookInfo.tocUrl")

    def test_empty_or_unknown_rule_reports_why_it_cannot_land(self):
        empty = resolve_url_rule({}, "content")
        self.assertEqual(empty.path, "")
        self.assertIn("ruleToc.chapterUrl", empty.reason)
        unknown = resolve_url_rule({}, "nope")
        self.assertEqual(unknown.path, "")
        self.assertIn("没有这一步的 URL 规则", unknown.reason)

    def test_one_source_stage_resolves_to_one_rule_path_across_consumers(self):
        """补丁落点 / 请求身份 / 静态检查 / 引擎复核必须认同一张表、同一个落点。"""
        from core import request_context
        from core.quality import static_misconfig_notes

        source = _src()  # tocUrl 为空 -> 目录规则回落 ruleSearch.bookUrl
        out = apply_request_options(source, "toc", {"webView": True})
        self.assertEqual(out["path"], "ruleSearch.bookUrl")
        patched = out["source"]
        self.assertEqual(patched["ruleSearch"]["bookUrl"],
                         'class.a@href##$##,{"webView":true}')
        # 请求身份与生效条件读的是同一个回落落点
        self.assertTrue(request_context.rule_has_webview(patched, "toc"))
        ident = request_context.request_identity_from_result(
            patched, "toc", {"steps": [{"name": "toc", "url": "https://x.com/toc"}]})
        self.assertTrue(ident.web_view)
        req = request_context.effective_request(
            "toc", patched, url="https://x.com/toc", base_url="https://x.com/toc")
        self.assertTrue(req.web_view)
        self.assertIn("webView", req.key)
        # 静态扫描也认这条规则（webJs 误报消失）
        notes = static_misconfig_notes({**patched, "ruleContent": {"webJs": "return 1"}})
        self.assertEqual([n for n in notes if "webJs" in n], [])
        # 引擎复核按同一条规则判 webView 生效
        step, key, why = webview_verify_key(
            "toc", patched, keyword="k", toc_url="https://x.com/toc")
        self.assertEqual((step, why), ("toc", ""))
        self.assertIn("webView", key)

    def test_each_shape_gets_its_own_landing(self):
        """四种形态四种落法 + 两种「不敢改」要如实拒绝。"""
        cases = [
            # 字面量：没有选项就接一段；已有选项**并进那段 JSON**（追加第二段会被丢）
            ("https://x.com/s?q={{key}}", True,
             'https://x.com/s?q={{key}},{"webView":true}'),
            ('https://x.com/s,{"method":"POST"}', True,
             'https://x.com/s,{"method":"POST","webView":true}'),
            # 取值规则：没有 `##` 就加一段行尾替换
            ("tag.a@href", False, 'tag.a@href##$##,{"webView":true}'),
            # 已含 `##`：并进**现有 replacement**，第 4 段的 replaceFirst 要保住
            # （上游只认三段 + 第 4 段当标志：直接追加会被吞掉，还可能误开 replaceFirst）
            ("a@href##^##https://x.com", False, 'a@href##^##https://x.com,{"webView":true}'),
            ("a@href##p##r##1", False, 'a@href##p##r,{"webView":true}##1'),
        ]
        for text, literal, want in cases:
            after, shape, why = patch_url_rule(text, literal=literal)
            self.assertEqual((after, why), (want, ""), "%s → %s" % (text, shape))

        for text, literal, why_want in (
            ('https://x.com/s,{"method":', True, "不是能解析的 JSON"),
            ("a##b##c##d##e", False, "段数超过上游支持的四种形态"),
        ):
            after, _shape, why = patch_url_rule(text, literal=literal)
            self.assertEqual(after, "")
            self.assertIn(why_want, why)

    def test_already_configured_is_a_noop(self):
        for text, literal, step, src in (
            ('https://x.com/s,{"webView":true}', True, "search", {"searchUrl": None}),
            ('a@href##$##,{"webView":true}', False, "content", {}),
        ):
            after, shape, why = patch_url_rule(text, literal=literal)
            self.assertEqual((after, shape, why), (text, "already", ""))
            source = _src()
            source["searchUrl"] = text if literal else source["searchUrl"]
            if not literal:
                source["ruleToc"]["chapterUrl"] = text
            out = apply_request_options(source, step, {"webView": True})
            self.assertIsNone(out["source"])

    def test_already_configured_reports_already_without_changes(self):
        source = _src()
        source["searchUrl"] = 'https://x.com/s?q={{key}},{"webView":true}'
        out = verify_webview(source, "search")
        self.assertEqual(out.status, "already")
        self.assertFalse(out.changed)
        self.assertEqual(out.before, "")
        self.assertEqual(out.source["searchUrl"], source["searchUrl"])

    def test_multi_line_template_is_patched_line_by_line(self):
        """真实库里 2165 条 exploreUrl 有 1792 条是多行——逐行落，空行不动。"""
        out = apply_request_options({"exploreUrl": "https://a.com/1\n\nhttps://a.com/2"}, "explore", {"webView": True})
        self.assertEqual(out["source"]["exploreUrl"],
                         'https://a.com/1,{"webView":true}\n\nhttps://a.com/2,{"webView":true}')


class VerifyTests(unittest.TestCase):
    """复核：跑**产出那个地址的那一步**，解析产出的地址（不是看子串）。"""

    def test_content_is_verified_on_the_toc_step_which_produces_the_address(self):
        seen = {}

        def fake(source, key, **kw):
            seen["key"] = key
            seen["chapterUrl"] = (source.get("ruleToc") or {}).get("chapterUrl")
            return {"steps": [{"name": "toc", "verdict": "pass", "url": "https://x.com/toc",
                               "structured": {"chapters": [
                                   {"chapter_url": 'https://x.com/1.html,{"webView":true}'}]}}]}

        out = verify_webview(_src(), "content", toc_url="https://x.com/toc", runner=fake)
        self.assertEqual(out.status, "applied")
        self.assertTrue(out.changed)
        self.assertTrue(out.produced)
        self.assertEqual(out.scope, "produced-by-toc")
        # 跑的是**目录步**（chapterUrl 在那里求值）；验的是改后的源
        self.assertEqual(seen["chapterUrl"], 'tag.a@href##$##,{"webView":true}')
        self.assertIn("x.com/toc", seen["key"])

    def test_a_swallowed_option_does_not_pass(self):
        """三条失效路径都要判失败：没进产出、**双选项**（解析不出）、这一步变坏。"""
        for chapters, verdict, want_status, why_want in (
            (["https://x.com/1.html"], "pass", "rejected", "解析不出 webView"),
            # 双选项：上游只取第一个 `,{` 之后的内容 → 整段 JSON 解不出 → webView 丢了
            (['https://x.com/1.html,{"method":"POST"},{"webView":true}'], "pass",
             "rejected", "解析不出 webView"),
            (['https://x.com/1.html,{"webView":true}'], "fail", "unverified", "内容为空"),
        ):
            def fake(_s, **_kw):
                return {"steps": [{"name": "toc", "verdict": verdict, "url": "https://x.com/toc",
                                   "detail": "内容为空",
                                   "structured": {"chapters": [{"chapter_url": c}
                                                               for c in chapters]}}]}

            out = verify_webview(_src(), "content", toc_url="https://x.com/toc", runner=fake)
            self.assertEqual(out.status, want_status, chapters)
            self.assertIsNone(out.source)
            self.assertIn(why_want, out.reason)

    def test_a_run_that_could_not_finish_is_retried_and_never_blamed_on_the_option(self):
        """「验不成」与「验不通过」要分开：站点一次超时不许写成「选项被吞掉」。"""
        calls = []

        def flaky(_s, **_kw):
            calls.append(1)
            if len(calls) == 1:
                return {"steps": [{"name": "toc", "ok": False, "verdict": "fail",
                                   "detail": "java.io.InterruptedIOException: timeout"}]}
            return {"steps": [{"name": "toc", "verdict": "pass", "url": "https://x.com/toc",
                               "structured": {"chapters": [
                                   {"chapter_url": 'https://x.com/1.html,{"webView":true}'}]}}]}

        out = verify_webview(_src(), "content", toc_url="https://x.com/toc", runner=flaky)
        self.assertEqual(out.status, "applied", out.reason)
        self.assertEqual(len(calls), 2, "验不成要再来一次，不是直接判否决")

        out2 = verify_webview(
            _src(), "content", toc_url="https://x.com/toc",
            runner=lambda _s, **_k: {"steps": [{"name": "toc", "verdict": "fail",
                                                "detail": "timeout"}]})
        self.assertEqual(out2.status, "unverified")
        self.assertIn("没跑成，验不了", out2.reason)
        self.assertNotIn("解析不出", out2.reason)

    def test_next_content_is_refused_while_the_engine_hides_that_address(self):
        """引擎不产出下一页地址 → 复核无从下手 → **先不落**（没闸的改动不进源）。"""
        source = _src()
        source["ruleContent"] = {"nextContentUrl": "class.next@href"}
        out = verify_webview(source, "nextContent", keyword="我")
        self.assertEqual(out.status, "rejected")
        self.assertIsNone(out.source)
        self.assertIn("不产出这一步的地址", out.reason)


class CharsetRepairTests(unittest.TestCase):
    """搜索页编码壳：只给 searchUrl 加 charset，不在测试里绑定任何站点。"""

    def test_charset_option_is_added(self):
        out = apply_request_options({"searchUrl": "https://example.com/s?q={{key}}"}, "search", {"charset": "UTF-8"})
        self.assertEqual(out["source"]["searchUrl"],
                         'https://example.com/s?q={{key}},{"charset":"UTF-8"}')

    def test_repair_uses_search_product_as_acceptance(self):
        result = {
            "steps": [{"name": "search", "page_id": "p"}],
            "pages": [{"id": "p", "url": "https://example.com/s?q=中文",
                       "page_layer": {"navigation": {
                           "kind": "script_location",
                           "target": "https://example.com/s?q=%E4%B8%AD%E6%96%87",
                           "needs_url_encoding": True}}}],
        }

        def fake(_source, **_kw):
            return {"steps": [{"name": "search", "verdict": "pass",
                               "structured": {"items": [{"name": "x",
                                                         "book_url": "https://example.com/b/1"}]}}]}

        out = repair_search_encoding(
            {"bookSourceUrl": "https://example.com", "searchUrl": "https://example.com/s?q={{key}}"},
            result, keyword="中文", runner=fake)
        self.assertEqual(out.status, "applied")
        self.assertIn('"charset":"UTF-8"', out.source["searchUrl"])


class VerifyKeyTests(unittest.TestCase):
    """复核 key 构造：搜索/发现步用关键词/发现页 URL；页面步（toc）用地址 + 保存后选项。"""

    def test_search_steps_use_keyword_or_explore_url(self):
        step, key, why = webview_verify_key(
            "bookUrl", _src(), keyword="KW", toc_url="https://x.com/toc")
        self.assertEqual((step, key, why), ("search", "KW", ""))
        step, key, why = webview_verify_key(
            "explore", {"exploreUrl": "https://x.com/top"}, keyword="KW")
        # 发现步的 key 带 EXPLORE_PREFIX（发现::），不是裸地址
        self.assertEqual((step, key, why), ("explore", "发现::https://x.com/top", ""))

    def test_page_step_uses_url_and_saved_options(self):
        src = _src()
        src["ruleBookInfo"]["tocUrl"] = 'class.t@href##$##,{"webView":true}'
        step, key, why = webview_verify_key(
            "toc", src, keyword="KW", toc_url="https://x.com/toc")
        self.assertEqual(step, "toc")
        self.assertIn("x.com/toc", key)
        self.assertIn("webView", key)
        self.assertEqual(why, "")

    def test_missing_inputs_return_reason_not_exception(self):
        _step, key, why = webview_verify_key("toc", _src(), keyword="", toc_url="")
        self.assertTrue(why)
        self.assertEqual(key, "")
        _step2, _key2, why2 = webview_verify_key("search", _src(), keyword="")
        self.assertTrue(why2)


class SourceScopeTests(unittest.TestCase):
    """源级请求头：补丁路径是 `header`，复核跑**失败的那一步本身**。"""

    def test_source_scope_patches_the_header_and_verifies_the_failed_step(self):
        out = apply_request_options({"header": '{"A":"1"}'}, "content",
                                    {"Referer": "https://x.com/"}, scope="source")
        self.assertEqual(out["path"], "header")
        self.assertIn("Referer", out["source"]["header"])
        already = apply_request_options(out["source"], "content",
                                        {"Referer": "https://x.com/"}, scope="source")
        self.assertEqual((already["path"], already["shape"]), ("header", "already"))

        self.assertEqual(
            failed_step_key("content", chapter_url="https://x.com/1"),
            ("content", "--https://x.com/1", ""))
        self.assertEqual(
            failed_step_key("bookUrl", book_url="https://x.com/b/1"),
            ("bookUrl", "https://x.com/b/1", ""))
        self.assertTrue(failed_step_key("content")[2])
        # 单步调试（从详情 / 章节 URL 起跑）：那一步自己的 url 就是复核地址
        one = verify_inputs({}, {"steps": [{"name": "bookUrl", "url": "https://x/b/1"}]},
                            {"key": "https://x/b/1"})
        self.assertEqual(one["book_url"], "https://x/b/1")
        one = verify_inputs({}, {"steps": [{"name": "content", "url": "https://x/c/1"}]},
                            {"key": "--https://x/c/1"})
        self.assertEqual(one["chapter_url"], "https://x/c/1")

        seen = {}

        def fake(_s, key, **_kw):
            seen["key"] = key
            return {"steps": [{"name": "content", "verdict": "pass"}]}

        verified = verify_option(
            {"bookSourceUrl": "https://x.com", "header": '{"A":"1"}'}, "content",
            apply=lambda src: apply_request_options(
                src, "content", {"Referer": "https://x.com/"}, scope="source"),
            accept=lambda *_args: (True, ""),
            run_target=failed_step_key(
                "content", chapter_url="https://x.com/1")[:2],
            proxy="direct", runner=fake)
        self.assertEqual(verified.status, "applied")
        self.assertTrue(seen["key"].startswith("--https://x.com/1"))

    def test_already_candidate_does_not_stop_the_next_candidate(self):
        tried = []

        def fake(_source, _stage, *, apply, **_kw):
            out = apply(_source)
            tried.append(out["after"])
            if len(tried) == 1:
                return WebViewOutcome(status="already", changed=False,
                                      path=out["path"], source=_source)
            return WebViewOutcome(status="applied", changed=True, path=out["path"],
                                  before=out["before"], after=out["after"],
                                  source=out["source"])

        with mock.patch.object(repair_job, "verify_option", fake):
            out = repair_job.autofix_stage(
                _src(), "search", kind="decode_failed", keyword="k")
        self.assertEqual(out.status, "applied")
        self.assertEqual(len(tried), 2, "already 的候选不能终止后续候选")
        self.assertEqual(out.candidate.options, {"charset": "UTF-8"})
        self.assertEqual([(p.path, p.after) for p in out.patches],
                         [("searchUrl", 'https://x.com/s?q={{key}},{"charset":"UTF-8"}')])

    def test_applied_without_a_patch_path_is_a_contract_error(self):
        """复核说通过了却给不出落点：写不了任何字段，不能当 applied 收下。"""
        def fake(_source, _stage, *, apply, **_kw):
            out = apply(_source)
            return WebViewOutcome(status="applied", changed=True, path="",
                                  before=out["before"], after=out["after"],
                                  source=out["source"])

        with mock.patch.object(repair_job, "verify_option", fake):
            with self.assertRaises(RuntimeError):
                repair_job.autofix_stage(
                    _src(), "search", kind="decode_failed", keyword="k")


if __name__ == "__main__":
    unittest.main()
