# -*- coding: utf-8 -*-
"""失败分类的 golden 表：事实 -> (缺口码, 失败种类)。不联网、不碰引擎。"""
import unittest

from core.request_conditions import (FailureEvidence, GAP_ENGINE_ERROR, GAP_OK,
                                     GAP_REQUEST_CONDITION, GAP_SCRIPT_ERROR,
                                     GAP_UNKNOWN, KIND_BLOCKED,
                                     KIND_DECODE_FAILED, KIND_ENGINE_ERROR,
                                     KIND_NEEDS_RENDER, KIND_OK,
                                     KIND_SCRIPT_ERROR, KIND_UNKNOWN,
                                     classify_failure)


class FailureClassifyTests(unittest.TestCase):
    def test_golden_table(self):
        cases = [
            (FailureEvidence(step={
                "verdict": "fail",
                "detail": "ScriptException: Error: Malformed UTF-8 data"}),
             GAP_REQUEST_CONDITION, KIND_DECODE_FAILED),
            (FailureEvidence(step={
                "verdict": "fail",
                "values": ["com.script.ScriptException: Error: Malformed UTF-8 data"]}),
             GAP_REQUEST_CONDITION, KIND_DECODE_FAILED),
            (FailureEvidence(step={
                "verdict": "fail",
                "detail": 'ReferenceError: "bhost" is not defined'}),
             GAP_SCRIPT_ERROR, KIND_SCRIPT_ERROR),
            (FailureEvidence(step={
                "verdict": "fail",
                "detail": "com.script.ScriptException: Error: boom"}),
             GAP_SCRIPT_ERROR, KIND_SCRIPT_ERROR),
            (FailureEvidence(step={
                "verdict": "fail",
                "detail": "java.lang.Exception: Koin MissingDefinitionFoundException"}),
             GAP_ENGINE_ERROR, KIND_ENGINE_ERROR),
            (FailureEvidence(step={"verdict": "fail"},
                             page_layer={"navigation": {"needs_url_encoding": True}}),
             GAP_REQUEST_CONDITION, KIND_DECODE_FAILED),
            (FailureEvidence(step={"verdict": "fail"}, page_layer={"layer": "L3"}),
             GAP_REQUEST_CONDITION, KIND_NEEDS_RENDER),
            # 渲染试过但失败：同一个修复再跑只会得到同一条原因
            (FailureEvidence(step={"verdict": "fail"}, page_layer={"layer": "L3"},
                             render_reason="browser_unavailable"),
             GAP_UNKNOWN, KIND_UNKNOWN),
            (FailureEvidence(step={"verdict": "fail"},
                             page_layer={"layer": "", "unsure": True}),
             GAP_REQUEST_CONDITION, KIND_BLOCKED),
            # agent_plan 的上下文没有 page_layer：只认显式的「没渲染」事实
            (FailureEvidence(step={"verdict": "fail"}, rendered=False,
                             step_name="content", layer="L2"),
             GAP_REQUEST_CONDITION, KIND_NEEDS_RENDER),
            # 渲染试过但失败：原因另有出处，不冒充「没走渲染」
            (FailureEvidence(step={"verdict": "fail"}, rendered=False,
                             render_reason="browser_unavailable",
                             step_name="content", layer="L2"),
             GAP_UNKNOWN, KIND_UNKNOWN),
            (FailureEvidence(step={"verdict": "fail", "detail": "something odd"}),
             GAP_UNKNOWN, KIND_UNKNOWN),
            (FailureEvidence(step={"verdict": "pass"}, page_layer={"layer": "L1"}),
             GAP_OK, KIND_OK),
        ]
        for ev, want_gap, want_kind in cases:
            with self.subTest(ev=ev):
                gap, kind, _ = classify_failure(ev)
                self.assertEqual((gap, kind), (want_gap, want_kind))


if __name__ == "__main__":
    unittest.main()
