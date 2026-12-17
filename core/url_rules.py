# -*- coding: utf-8 -*-
"""URL 规则（产出地址、能被请求、因而承载 URL 选项的那几条规则）的唯一表与解析。

上游 `AnalyzeUrl` 只从**地址规则产出的 URL** 末尾解析 `,{...}` 选项。表里六条就是
上游产出地址的规则全集（核实过的上游行为见各条注释）；静态 webView 扫描、请求条件
补丁落点、保存后请求身份与引擎复核目标都从这里取，别处不再各留一张表。

`rule_path_value` / `set_rule_path_value` / `patch_url_rule` 也放这里：它们操作的是
同一批规则路径与同一种 URL 选项形态，和表分开维护迟早漂。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Tuple

from core.urls import ensure_option

#: 规则形态（`##$##`）追加用的选项原文；地址形态统一走 `core.urls.ensure_option`。
WEBVIEW_OPTION = ',{"webView":true}'


@dataclass(frozen=True)
class UrlRuleSpec:
    """一条 URL 规则的全部结构事实。"""

    stage: str
    #: 源里的规则路径（点分）；主规则为空时的回落见 `fallback`。
    path: str
    #: true = URL 字面量模板（searchUrl / exploreUrl），false = 产出地址的取值规则。
    literal: bool = False
    #: 主规则为空时上游会回落到的阶段（`toc` → 详情页产出的 `bookUrl`）。
    fallback: str = ""
    #: 复核这项改动要跑的引擎步骤（空 = 没有复核口径）。
    verify_step: str = ""
    #: 复核那一步的 structured 里，产出地址所在的列表/字段（空 = 读该步的 url）。
    produced_bag: str = ""
    produced_field: str = ""
    #: 没有复核口径时给用户的明确原因。
    unavailable_reason: str = ""


#: 上游产出地址的规则全集（一次核实，不一边收录一边排除）：
#:   - searchUrl / exploreUrl：URL 模板，App 直接用；
#:   - ruleSearch.bookUrl：搜索结果逐条产出的详情页地址；
#:   - ruleBookInfo.tocUrl：目录页地址；为空时上游拿详情页地址当目录页（回落 bookUrl）；
#:   - ruleToc.chapterUrl：`BookChapter.url`，正文请求用的就是它；
#:   - ruleContent.nextContentUrl：`BookContent` 用 `getStringList(..., isUrl=true)`
#:     解析正文分页地址，选项会随地址被 `AnalyzeUrl` 读到。引擎暂不产出下一页地址，
#:     所以 `verify_step` 为空并带拒绝原因。
URL_RULES: Dict[str, UrlRuleSpec] = {
    "search": UrlRuleSpec(
        "search", "searchUrl", literal=True, verify_step="search"),
    "explore": UrlRuleSpec(
        "explore", "exploreUrl", literal=True, verify_step="explore"),
    "bookUrl": UrlRuleSpec(
        "bookUrl", "ruleSearch.bookUrl", verify_step="search",
        produced_bag="items", produced_field="book_url"),
    "toc": UrlRuleSpec(
        "toc", "ruleBookInfo.tocUrl", fallback="bookUrl", verify_step="toc"),
    "content": UrlRuleSpec(
        "content", "ruleToc.chapterUrl", verify_step="toc",
        produced_bag="chapters", produced_field="chapter_url"),
    "nextContent": UrlRuleSpec(
        "nextContent", "ruleContent.nextContentUrl",
        unavailable_reason="引擎现在不产出这一步的地址，复核无从下手（先不自动落）"),
}


@dataclass(frozen=True)
class ResolvedUrlRule:
    """`resolve_url_rule` 的结果：实际落点、原文、形态与读不到时的原因。"""

    stage: str
    path: str = ""
    value: str = ""
    literal: bool = False
    fallback: bool = False
    reason: str = ""


def rule_path_value(source: Dict[str, Any], path: str) -> str:
    """按 ``ruleSearch.bookUrl`` 这种点分路径取源里的规则原文（空串 = 没配）。"""
    cur: Any = source or {}
    for part in str(path or "").split("."):
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(part)
    return "" if cur is None else str(cur)


def set_rule_path_value(source: Dict[str, Any], path: str, value: str) -> None:
    """按点分路径写回（缺的组补上）。``ruleSearch.bookUrl`` → ``source["ruleSearch"]["bookUrl"]``。"""
    parts = [p for p in str(path or "").split(".") if p]
    if not parts:
        return
    cur: Any = source
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def resolve_url_rule(source: Dict[str, Any], stage: str) -> ResolvedUrlRule:
    """解析一个阶段实际产出 URL 的规则：主路径 → 上游回落 → 明确原因。

    读不到落点不返回假路径：`reason` 里说清是哪个阶段没有表项，还是哪几条规则都空。
    """
    key = str(stage or "")
    spec = URL_RULES.get(key)
    if spec is None:
        return ResolvedUrlRule(
            key, reason="没有这一步的 URL 规则：%s" % (key or "（空）"))
    candidates = [spec]
    if spec.fallback:
        fallback = URL_RULES.get(spec.fallback)
        if fallback is not None:
            candidates.append(fallback)
    for index, candidate in enumerate(candidates):
        value = rule_path_value(source, candidate.path)
        if value.strip():
            return ResolvedUrlRule(
                key, path=candidate.path, value=value, literal=candidate.literal,
                fallback=index > 0)
    return ResolvedUrlRule(
        key, literal=spec.literal,
        reason="这一步的 URL 规则为空：%s（没有可挂的位置）"
               % "、".join(candidate.path for candidate in candidates))


def url_rule_path(source: Dict[str, Any], stage: str) -> str:
    """该阶段实际产出 URL 的规则路径（含 toc 回落）；没有落点返回空串。"""
    return resolve_url_rule(source, stage).path


def _patch_literal(text: str) -> Tuple[str, str, str]:
    """URL 字面量（`searchUrl` 的一行）加选项 → ``(改后, 形态, 原因)``。原因非空 = 没改。"""
    after, state, why = ensure_option(text, "webView", True)
    if why:
        return "", "", why
    if state == "already":
        return text, "already", ""
    return after, "literal-" + state, ""


def _patch_rule(text: str) -> Tuple[str, str, str]:
    """取值规则加选项 → ``(改后, 形态, 原因)``。

    **两种形态两种落法**（依据是上游 `AnalyzeRule` 的 `##` 语义，不是猜）：
      - 无 ``##``：追加一段行尾替换（`rule##$##,{...}`，每条产出都被补上）；
      - 已含 ``##``：选项并进**现有 replacement**。上游只认三段（`rule##匹配##替换`），
        第 4 段只是 `replaceFirst` 标志——直接追加第 4/5 段会被吞掉，还可能把
        `replaceFirst` 误打开（真实库里 169 条 `chapterUrl`、100 条 `bookUrl` 命中）。
        并进去之后，选项落在替换结果的位置上；正则只匹配了 URL 的一部分时它会落在 URL
        中间——那种做法**复核会判失败**（产出的地址解析不出选项），据此不动源。
    """
    if "webView" in text:
        return text, "already", ""
    segments = text.split("##")
    if len(segments) == 1:
        return text + "##$##" + WEBVIEW_OPTION, "rule-append", ""
    rule, regex = segments[0], segments[1]
    repl = segments[2] if len(segments) > 2 else ""
    flag = segments[3] if len(segments) > 3 else None
    fused = repl + WEBVIEW_OPTION
    parts = [rule, regex, fused] + ([] if flag is None else [flag])
    return "##".join(parts), "rule-fuse", ""


def patch_url_rule(text: str, *, literal: bool = False) -> Tuple[str, str, str]:
    """给一条「产出 URL 的规则」加上 webView 选项 → ``(改后文本, 形态, 原因)``。

    原因非空 = **没改成**：调用方据此如实报出并**不动源**（AGENTS #4）。
    形态给事件与排障用：``already`` / ``literal-append`` / ``literal-merge`` /
    ``literal-lines`` / ``rule-append`` / ``rule-fuse``。
    """
    text = str(text or "")
    if not text.strip():
        return "", "", "那条规则是空的"
    if literal and "\n" in text:
        # 多行 URL 模板（真实库里 2165 条 exploreUrl 有 1792 条是多行）：逐行处理。
        out, changed = [], False
        for line in text.split("\n"):
            if not line.strip():
                out.append(line)
                continue
            after, shape, why = _patch_literal(line)
            if why:
                return "", "", "%s（多行模板里的一行）" % why
            changed = changed or shape != "already"
            out.append(after)
        return "\n".join(out), ("literal-lines" if changed else "already"), ""
    if literal:
        return _patch_literal(text)
    if len(text.split("##")) > 4:
        return "", "", "这条规则的 `##` 段数超过上游支持的四种形态，不敢改"
    return _patch_rule(text)
