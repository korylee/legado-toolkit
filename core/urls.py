# -*- coding: utf-8 -*-
"""URL 工具。从 add_source 抽出，避免 core 反向依赖 services。"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple
from urllib.parse import urljoin, urlparse

#: Legado 的 URL 选项分隔：``url,{json}``。逗号两侧允许空白（实测源里见过）。
#: 与 ``AnalyzeUrl.paramPattern`` 同语义（钉在 tests/test_checker_judge.py 的 UrlOptionTests）。
_URL_OPTION_RE = re.compile(r"\s*,\s*(?=\{)")








def inherit_rule_options(new_rule: str, old_rule: str) -> str:
    """新规则只给了选择器时，**保留原规则尾部的 URL 选项**（如 `,{"webView":true}`）。

    为什么必须继承：URL 选项是**源的请求策略**，不是选择器的一部分。候选/模型只提议
    `a@href`，落源时直接赋值会把 `a@href##$##,{"webView":true}` 的选项抹掉——章节页
    不再渲染，正文规则（`webJs` + `@js:result`）拿到整页 HTML（实测小爱漫画）。

    返回新规则：旧选项在前、新选项覆盖同名键；新规则自己没带 `##$##` 而旧规则带时，
    按旧规则的形态补上分隔符（`##$##` 是规则形态追加选项的唯一写法）。
    """
    new = str(new_rule or "")
    old = str(old_rule or "")
    if not new or not old:
        return new
    new_carrier = RuleCarrier.parse(new, strict=False)
    old_carrier = RuleCarrier.parse(old, strict=False)
    new_base, new_opts = new_carrier.selector, new_carrier.options
    old_base, old_opts = old_carrier.selector, old_carrier.options
    if not old_opts:
        return new
    merged = {**old_opts, **new_opts}
    if "##$##" in new_base:
        sep = ""
    elif "##" not in new_base and "##$##" in old_base:
        sep = "##$##"
    else:
        # 新规则自带别的 `##` 改写段：不猜怎么并，按原样放过（选项由调用方另行处理）。
        return new
    return with_options(new_base + sep, merged)





class RuleOptionError(ValueError):
    """URL 规则尾部的选项不是合法 JSON 对象。

    与 `RuleCarrier.parse(..., strict=False)` 的「解不出就当没有」不同：这里是**判定**，解析失败必须
    让调用方看到原因（AGENTS #4），不能静默按无选项发请求。
    """

    code = "RULE_OPTION_JSON_INVALID"

    def __init__(self, rule: str, detail: str = "", problem: str = "json"):
        self.rule = str(rule or "")
        self.detail = str(detail or "")
        self.problem = problem          # "json"（解不出）/ "object"（不是 dict）
        super().__init__("%s：%s" % (self.code, self.detail or self.rule[:120]))


@dataclass
class RuleCarrier:
    """一条 URL 规则的**唯一中间表示**：选择器/地址 + 选项对象。

    解析（文本 → 对象）与序列化（对象 → 文本）都只经这一个类型，别处不再自己
    `json.loads`/拼 `,{}`。`selector` 原样保留（含 `##$##` 等改写段）。
    """

    selector: str
    options: Dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def split_raw(text: str) -> Tuple[str, "str | None"]:
        """``(裸地址, 选项原文或 None)``——把「有没有选项」与「选项是什么」分开问。"""
        value = str(text or "")
        m = _URL_OPTION_RE.search(value)
        return (value, None) if not m else (value[:m.start()], value[m.end():])

    @classmethod
    def parse(cls, rule: str, *, strict: bool = True) -> "RuleCarrier":
        """唯一解析入口。strict=True 判错（保存/提交边界）；False 对齐 App 的宽松切分。"""
        text = str(rule or "")
        bare, raw = cls.split_raw(text)
        if raw is None:
            return cls(bare)
        try:
            opts = json.loads(raw)
        except Exception:
            # App 先用 GSONStrict、失败再用**宽松 GSON**（AnalyzeUrl.kt:230-235）：
            # 单引号/无引号键在 App 里是能读的，只是会打一条「格式不规范」的日志。
            # 这里必须跟着读得出来，否则「App 带 webView、我们当没有」。
            try:
                opts = json.loads(raw.replace("'", '"'))
            except Exception as exc:
                if strict:
                    raise RuleOptionError(text, "选项不是合法 JSON（%s）" % exc, "json") from exc
                return cls(bare)
        if not isinstance(opts, dict):
            if strict:
                raise RuleOptionError(text, "选项不是 JSON 对象", "object")
            return cls(bare)
        return cls(bare, opts)

    def set(self, name: str, value: Any) -> "RuleCarrier":
        merged = dict(self.options)
        merged[name] = value
        return RuleCarrier(self.selector, merged)

    def render(self) -> str:
        if not self.options:
            return self.selector
        return self.selector + "," + json.dumps(
            self.options, ensure_ascii=False, separators=(",", ":"))





def parse_rule_options(rule: str) -> RuleCarrier:
    """严格解析 ``selector,{json}``；失败抛 :class:`RuleOptionError`（供边界判定）。"""
    return RuleCarrier.parse(rule, strict=True)


def with_options(selector: str, options: Dict[str, Any]) -> str:
    """由选择器与选项对象生成规则文本（**唯一序列化入口**，只产合法 JSON）。"""
    return RuleCarrier(str(selector or ""), dict(options or {})).render()





def ensure_option(text: str, name: str, value: Any = True) -> Tuple[str, str, str]:
    """给一条地址保证带 `name: value` → ``(改后, state, reason)``。reason 非空 = 没改。

    state：``already``（已有同值）/ ``appended``（原来没有选项，尾部接一段）/
    ``merged``（已有一段可解析的选项，并进去）/ ``bad``（选项解不出，不能瞎接）。

    为什么不能只查子串再拼：上游只取**第一个** `,{` 之后的内容，拼成两段会让前一段被
    静默吃掉；而「解不出」与「没有选项」是相反的处理（前者不许动，后者可以接）——
    这正是 `RuleCarrier.split_raw` 存在的理由。
    """
    raw = str(text or "")
    if not raw.strip():
        return "", "", "地址为空"
    bare, tail = RuleCarrier.split_raw(raw)
    if tail is None:
        return with_options(raw, {name: value}), "appended", ""
    try:
        carrier = RuleCarrier.parse(raw, strict=True)
    except RuleOptionError as exc:
        return "", "", ("已经带了一段选项，但它不是能解析的 JSON"
                        if exc.problem == "json" else "带的那段选项不是对象")
    opts = carrier.options
    if opts.get(name) == value or (value is True and opts.get(name)):
        return raw, "already", ""
    return with_options(carrier.selector, {**opts, name: value}), "merged", ""


def abs_url(base_url: str, href: str) -> str:
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith(("http://", "https://")):
        return href
    return urljoin(base_url or "", href)


def toc_url_looks_like_chapter(toc_value: str, book_url: str) -> bool:
    """目录页规则取到的是不是「本书某章节」的地址。

    详情页本身是目录页时，`ruleBookInfo.tocUrl` 应留空；AI 常把第一条章节链接
    （如 ``/97068-E9Q82/1.html``）当目录页。这里只回答形状，不猜站点：
    同一本书路径下、最后一段像章节文件（``1.html`` / ``12.php``）就当章节链接。
    """
    toc = RuleCarrier.parse(str(toc_value or ""), strict=False).selector
    book = RuleCarrier.parse(str(book_url or ""), strict=False).selector
    if not toc.strip() or not book.strip():
        return False
    toc_abs = abs_url(book_url, toc)
    book_abs = abs_url(book_url, book)
    toc_path = urlparse(toc_abs).path.rstrip("/")
    book_path = urlparse(book_abs).path.rstrip("/")
    if not book_path or not toc_path.startswith(book_path + "/"):
        return False
    tail = toc_path[len(book_path) + 1:]
    return bool(re.match(r"^\d+\.(?:html?|php|shtml)$", tail, re.I))


def rule_url(base_url: str, raw_value: str) -> str:
    """把**规则产出的 URL**变成可直接请求的地址：先剥 `,{json}` 选项，再补绝对地址。

    两件事必须一起做。选项里装的是 **App 才懂的东西**（`webView` / `method` /
    `body`），带上它去发请求必然拿不到页面——实测
    `.../1.html,{"webView":true}` 返回 **404**，同一个地址剥掉选项后返回 **200**。
    后果不是「少验一点」：`_probe_content` 会把 404 写成
    `正文请求失败(status=404)`，读起来像**源坏了**，而其实是我们拼错了地址
    ——AGENTS #4 的同一类错：不能把我们的问题说成源的问题。

    与 `core/debug_steps.py` 里那条**保留选项尾巴**的用法不同：那边要把 URL 连同
    选项一起当身份存起来（`absolute + tail`），这里只要一个能发的地址。
    """
    pure = RuleCarrier.parse(str(raw_value or ""), strict=False).selector
    return abs_url(base_url, pure)
