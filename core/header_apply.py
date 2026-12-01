# -*- coding: utf-8 -*-
"""把「图片需要请求头」落成源上的一处改动（**唯一实现**）。

两档落点按**风险**分，不按站点分：

- ``image``：正文规则自己产出 ``<img>`` 时，把请求头并进每张图的 URL 选项
  （``<img src="u,{"headers":{...}}">``）。只影响图片请求，页面请求一个都不动，
  所以**不需要全链复核**；
- ``source``：正文不是图片列表（或规则形态装不下）时，写源级 ``header``。
  它会带到搜索/详情/目录/正文，**必须复核**，复核不过就回滚。

调用方只提供「要写什么」和「怎么验」，不自己拼规则、不自己合并 JSON——
前端也不再有自己的改写实现。
"""
from __future__ import annotations

import copy
import json
from typing import Any, Callable, Dict, NamedTuple, Optional, Tuple

#: 正文规则恒等透传 `webJs` 产出：图片级落点只对这条规则成立。
IDENTITY_CONTENT_RULE = "@js:result"

#: 图片级改写：只认双引号 `src`（我们的生成模板统一用 fromCharCode(34) 产出），
#: 整条规则**不含反斜杠**——规则库对转义敏感，能不写就不写。
_IMAGE_RULE = ("@js:(function(){var h=String(result);var o='%s';"
               "return h.replace(/<img([^>]*)>/g,function(m){"
               "return m.replace(/src=\"([^\"]+)\"/,function(_s,u){"
               "return 'src=\"'+u+','+o+'\"';});});})()")


class HeaderApplyOutcome(NamedTuple):
    """一次请求头落源的结果：每条返回路径字段齐全。"""

    status: str          # applied | already | rejected | unverified
    scope: str           # image | source | ""
    written: Dict[str, str]
    changed: bool
    source: Optional[Dict[str, Any]] = None
    merged_header: str = ""
    reason: str = ""


def image_level_rule(required: Dict[str, str]) -> str:
    """把请求头并进每张 ``<img>`` 的 URL 选项；返回可直接存的正文规则。"""
    for value in required.values():
        if "'" in str(value):
            raise ValueError("请求头值里含单引号，装不进规则字面量")
    option = json.dumps({"headers": {str(k): str(v) for k, v in required.items()}},
                        ensure_ascii=False, separators=(",", ":"))
    return _IMAGE_RULE % option


def _image_rule_patchable(source: Dict[str, Any]) -> bool:
    content = str(((source or {}).get("ruleContent") or {}).get("content") or "").strip()
    return content == IDENTITY_CONTENT_RULE


def plan_scope(source: Dict[str, Any], required: Dict[str, str]) -> str:
    """这次该落到哪一层：``image``（只影响图片请求）还是 ``source``（影响全部请求）。

    判据只有结构：正文规则恒等透传（``@js:result``）才谈得上把请求头并进每张图；
    装不下（规则形态不符、或值里含单引号）就落源级。**范围由生产者声明**——
    调用方据此决定复核粒度（图片级重探、源级跑整链），而不是回头嗅探规则文本。
    """
    wanted = {str(k): str(v) for k, v in (required or {}).items() if str(v or "").strip()}
    if not wanted or not _image_rule_patchable(source):
        return "source"
    try:
        image_level_rule(wanted)
    except ValueError:
        return "source"
    return "image"


def apply_required_header(
    source: Dict[str, Any],
    required: Dict[str, str],
    *,
    scope: str = "",
    verify: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]] = None,
) -> HeaderApplyOutcome:
    """把 ``required`` 落到源上；``verify`` 给出时，复核不过就回滚。

    ``verify(source) -> (ok, why)``：调用方决定复核粒度（生成链跑整链、工作台跑
    一次单步）。判据只有一条：**改后的源必须仍然可用**。
    """
    wanted = {str(k): str(v) for k, v in (required or {}).items() if str(v or "").strip()}
    if not wanted:
        return HeaderApplyOutcome(status="already", scope="", written={}, changed=False,
                                  source=source, reason="不需要额外请求头")

    chosen = scope or plan_scope(source, wanted)
    if chosen == "image":
        try:
            rule = image_level_rule(wanted)
        except ValueError as exc:
            return _source_scope(source, wanted, verify, why=str(exc))
        patched = copy.deepcopy(source)
        rule_content = dict(patched.get("ruleContent") or {})
        rule_content["content"] = rule
        patched["ruleContent"] = rule_content
        return _finish(patched, source, wanted, "image", verify)

    return _source_scope(source, wanted, verify)


def _source_scope(source: Dict[str, Any], wanted: Dict[str, str],
                  verify: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]],
                  *, why: str = "") -> HeaderApplyOutcome:
    from core.fetch import merge_header_text, parse_source_header

    merged, merge_why = merge_header_text((source or {}).get("header"), wanted)
    if merge_why:
        return HeaderApplyOutcome(status="rejected", scope="source", written={},
                                  changed=False, reason=why or merge_why)
    # 「已包含」按**解析后的字典**判：`merged` 是重新序列化的文本，空格/键序/转义都不同，
    # 拿它跟原文比几乎永远不相等，会把已经有的头再写一遍。
    existing, _parse_why = parse_source_header((source or {}).get("header") or "")
    if all(str(existing.get(str(k), "")) == str(v) for k, v in wanted.items()):
        return HeaderApplyOutcome(status="already", scope="source", written=wanted,
                                  changed=False, source=source, merged_header=merged,
                                  reason="源 header 已包含这些值")
    patched = copy.deepcopy(source)
    patched["header"] = merged
    return _finish(patched, source, wanted, "source", verify)._replace(merged_header=merged)


def _finish(patched: Dict[str, Any], source: Dict[str, Any], written: Dict[str, str],
            scope: str, verify: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]]
            ) -> HeaderApplyOutcome:
    if verify is not None:
        ok, why = verify(patched)
        if not ok:
            return HeaderApplyOutcome(status="unverified", scope=scope, written=written,
                                      changed=False, source=source,
                                      reason=str(why or "复核没过，已回滚"))
    return HeaderApplyOutcome(status="applied", scope=scope, written=written,
                              changed=True, source=patched)
