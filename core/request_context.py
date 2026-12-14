# -*- coding: utf-8 -*-
"""保存后请求条件的唯一来源（RequestIdentity）。

调试、验收、补全、落地只能从这里取 URL/选项/请求头，避免「验收条件 != 保存条件」
（实测漫画团：json_body 材料下验过的 JSON 解析规则，保存到带 webView 的源上会
JSON.parse(HTML) 报错）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

WEBVIEW = "webView"


@dataclass(frozen=True)
class ProbeFact:
    """能力探测事实：三态，负向（unverifiable）不得当失败。"""

    verdict: str  # usable | unverifiable | absent
    required_header: Dict[str, str] = field(default_factory=dict)
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    note: str = ""


@dataclass(frozen=True)
class SourceProbe:
    """一次源级图片探测的完整结果（事实 + 合并后的 header）。"""

    fact: ProbeFact
    merged_header: str = ""
    header_error: str = ""


@dataclass(frozen=True)
class RequestIdentity:
    """保存后这条请求的完整身份：URL 选项（method/body/headers/charset/webView…）+ 派生字段。"""

    stage: str
    url: str
    key: str
    options: Dict[str, Any] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)
    error: str = ""

    @property
    def method(self) -> str:
        return str(self.options.get("method") or "GET").upper()

    @property
    def body(self) -> str:
        return str(self.options.get("body") or "")

    @property
    def charset(self) -> str:
        return str(self.options.get("charset") or "")

    @property
    def web_view(self) -> bool:
        return bool(self.options.get("webView"))

    def payload(self) -> Dict[str, Any]:
        return {"stage": self.stage, "url": self.url, "key": self.key,
                "method": self.method, "body": self.body, "charset": self.charset,
                "web_view": self.web_view, "options": dict(self.options),
                "headers": dict(self.headers), "error": self.error}


def step_url_rule(source: Dict[str, Any], stage: str) -> str:
    from core.autofill import STEP_URL_RULE

    path = str((STEP_URL_RULE.get(stage) or ("", False))[0])
    cur: Any = source
    for part in path.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return str(cur or "")


def rule_has_webview(source: Dict[str, Any], stage: str) -> bool:
    from core.urls import RuleCarrier

    return bool(RuleCarrier.parse(step_url_rule(source, stage), strict=False).options.get("webView"))


def header_map(source: Dict[str, Any]) -> Dict[str, str]:
    """源级请求头：复用 core.fetch.parse_source_header（JSON/换行/BOM/JS 标注一处判）。"""
    from core.fetch import parse_source_header

    raw = (source or {}).get("header")
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if v is not None}
    headers, _why = parse_source_header(raw if isinstance(raw, str) else str(raw or ""))
    return headers


def request_headers(source: Dict[str, Any], url: str = "") -> Dict[str, str]:
    """App 实际会发出的请求头：源级 header + 缺省 UA + **该地址自己带的 headers 选项**。

    「保存后一次请求会带什么」只有这一个算法——探测、验收、写源都读它：
      - 源级 header（`BaseSource.getHeaderMap`：缺 UA 时补全局 UA）；
      - 地址选项 ``url,{"headers":{...}}``：App 会把它们并进请求（`AnalyzeUrl`），
        图片级 Referer 就写在这里。只算前者会让「已经写在规则里」的头看起来仍然缺失。
    """
    from core.constants import DEFAULT_UA
    from core.urls import RuleCarrier

    headers = header_map(source)
    headers.setdefault("User-Agent", DEFAULT_UA)
    if url:
        options = RuleCarrier.parse(str(url), strict=False).options
        extra = (options or {}).get("headers") if isinstance(options, dict) else None
        if isinstance(extra, dict):
            headers.update({str(k): str(v) for k, v in extra.items() if v is not None})
    return headers


def request_identity_from_result(source: Dict[str, Any], stage: str, result: Any,
                                 *, key: str = "") -> "RequestIdentity":
    """从调试结果对应那一步的**实际请求地址**生成身份（唯一算法）。

    两个入口（调试任务、生成链）都从这里取：输入侧只有 key/关键词，没有地址；
    先跑后取，``url`` 才是引擎真正请求的那一页——不是规则模板，也不是关键词。
    结果里没有这一步/没有地址时 ``url`` 留空，不拿模板冒充地址（AGENTS #12）。
    选项常写在产出地址的规则上（如 searchUrl 的 method/body），所以仍以规则文本解析；
    规则为空时才退回实际地址。
    """
    from core.debug_result import step_of
    from core.urls import RuleCarrier

    row = step_of(result, stage, {}) or {}
    url = str(row.get("url") or "")
    source_rule = str(step_url_rule(source, stage) or url or "")
    options = dict(RuleCarrier.parse(source_rule, strict=False).options or {})
    return RequestIdentity(stage=stage, url=url, key=key, options=options,
                           headers=request_headers(source, source_rule))


def json_candidate_allowed(material_kind: str, source: Dict[str, Any], stage: str,
                           *, rendered: bool = False) -> bool:
    """json_body 材料能用 JSON 解析候选，前提是保存后这步不会渲染成 HTML。"""
    return (str(material_kind or "") == "json_body" and not rendered
            and not rule_has_webview(source, stage))


def effective_request(stage: str, source: Dict[str, Any], *,
                      rendered: bool = False, url: str = "", base_url: str = "",
                      has_webjs: bool = False, keyword: str = "",
                      explore_url: str = "") -> RequestIdentity:
    from core.debug_keys import build_key, render_key
    from core.urls import ensure_option

    force = bool(has_webjs) or rule_has_webview(source, stage)
    probe = str(url or "")
    error = ""
    if force and not rendered:
        try:
            probe = render_key(stage, str(base_url or ""))
        except ValueError:
            probe = str(url or "")
    try:
        probe = build_key(stage, probe, explore_url=explore_url, keyword=keyword)
    except ValueError as exc:
        # 拼 key 的输入不足（没有关键词 / 发现页没配）：**返回原因，不抛**——
        # 调用方（verify_webview）据此如实报「复核跑不了」，而不是让异常穿到任务层。
        return RequestIdentity(stage=stage, url=str(url or ""), key="",
                              options={}, headers=request_headers(source, str(url or "")),
                              error=str(exc))
    if force:
        after, _s, why = ensure_option(probe, WEBVIEW, True)
        if why:
            error = "地址选项解不出：%s" % why
        else:
            probe = after
    # 「这一步产出的地址」自己带的 headers 选项也要并进来（与 `request_headers` 同一算法）。
    from core.urls import RuleCarrier

    url_options = RuleCarrier.parse(str(url or ""), strict=False).options
    options: Dict[str, Any] = dict(url_options or {})
    if force:
        options[WEBVIEW] = True
    return RequestIdentity(stage=stage, url=str(url or ""), key=probe,
                          options=options,
                          headers=request_headers(source, str(url or "")),
                          error=error)
