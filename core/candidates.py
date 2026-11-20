# -*- coding: utf-8 -*-
"""从**我们补抓的那份 HTML** 里猜「这一步该写什么规则」——交互候选面板的唯一一份。

四类候选（每类的用途不同，别只给一类）：``link``（详情/章节链接）、``media``
（图片/音频）、``text``（正文块）、``list``（书目/章节列表的容器+条目）。
候选面板只展示与排序，**没有「试」**：验一条候选要走真引擎（「用这条」填进
表单 + 「重新调试本步」）。

三条设计约束（随实现从前端 ruleCandidates.js 下沉而来）：
  1. 用的是**补抓的原文**，不是渲染后的 DOM——App 走自己的 WebView，JS 注入的
     内容只在它那份里；候选取自原文才与「App 会看到什么」一致，也才和本地
     回放器能跑的东西一致。
  2. **每个候选都给出「它选出了几条 + 前几个值」**。不给样本的候选等于让用户
     再猜一次；而取到 0 条的候选要能一眼看出来。
  3. 排序是**启发式**（各 family 内写明），只影响顺序、不影响内容——排错的
     代价是"多看一眼"，不是"给错规则"。

实测口径（**与前端点选的 `selector.js` 同一 spec**，两边不许各改各的）：
``hits`` = 非空值条数；``uniq`` = 去重后的条数——「命中 1228」与「命中 1198」
在界面上都只是个数字，能分开它们的是去重与占比；``ratio`` = hits / 页面链接数。
"""

import re

from typing import List

from core.html import make_soup

KINDS = ("link", "media", "text", "list")

#: 正文块的最短文字量：低于它的元素不当正文候选（导航/标题噪声）
_TEXT_MIN_CHARS = 200
#: 同一父节点下少于这个数的同形子元素不成列表
_LIST_MIN_ITEMS = 3
#: 每条候选带几个示例值
_SAMPLE_COUNT = 3

_MEDIA_ATTRS = ("src", "data-original", "data-src")

#: 链接像不像「详情页 / 章节页」：含数字（书号/章节号）、或 .html、或路径够深。
#: 这条只用来**排序**——真正的判据是「取到几条 + 样本长什么样」，由用户看
_TARGET_RE = re.compile(r"\d")
_HTML_RE = re.compile(r"\.html?($|\?)", re.I)

# ---------------------------------------------------------------- 列表交集（容器）
#
# 移植自 `legado-source-generator`（MIT）的「列表交集」：用户/程序给出**两条同类条目**，
# 求公共 class 得出容器选择器。它补的是现有启发式的两个弱点：现有做法按「父节点下有
# 几条同形子元素」猜，且只取**第一个 class**、用后代空格——实测在 12 个真实漫画站上
# 它常产出 `.row .col-xs-4`、`.overflow-x-auto a` 这类栅格/工具类规则：条数碰巧对，
# 但一改版就失效，也容易过度匹配。交集算法产出 `ul.comic_list > li.comic_li`
# 这类语义 + 子代组合（同一批页面 12/12 条数与源一致）。
#
# **只增不替**：原启发式的候选照旧给出，排序仍按命中条数；用户照旧看「命中几条 + 样本」。

#: 不写进选择器的 class：框架/动效/序号类。判据是「它不表达结构」（AGENTS #12）。
_BLACKLIST_CLASS_RE = re.compile(
    r"^(?:css-.*|sc-.*|emotion-.*|makeStyles-.*|Mui.*|picker-.*|\d+)$")
#: **只收单词字符与 `-`/`_` 的 class**：`md:grid-cols-6` 这类 Tailwind 变体 class 写进
#: CSS 后，Legado 的解析器（jsoup）不保证认——给一条跑不通的选择器比不给更糟。
_SAFE_CLASS_RE = re.compile(r"^[\w-]+$", re.UNICODE)
#: 工具类前缀（Tailwind 等）：**不排除，排在语义类后面**——它们表达样式而非结构。
_UTILITY_PREFIXES = (
    "flex", "grid", "block", "inline", "hidden", "visible", "overflow", "relative",
    "absolute", "fixed", "sticky", "static", "w-", "h-", "min-w", "min-h", "max-w",
    "max-h", "p-", "px-", "py-", "pt-", "pb-", "pl-", "pr-", "m-", "mx-", "my-",
    "mt-", "mb-", "ml-", "mr-", "text-", "font-", "leading-", "tracking-",
    "whitespace", "bg-", "border", "rounded", "shadow", "ring-", "group", "items-",
    "justify-", "content-", "self-", "place-", "gap-", "space-", "order-", "col-",
    "row-", "z-", "top-", "bottom-", "left-", "right-", "cursor-", "select-",
    "pointer-events", "resize", "transition", "duration-", "delay-", "ease-",
    "transform", "scale-", "rotate-", "translate-", "opacity-", "truncate",
)
#: 一条选择器最多看几个 class（与上游 `maxSingle = 8` 同义）
_MAX_CLASSES = 8
#: 一次候选生成最多算几个兄弟组——每个都要跑一次 `soup.select` 验证，不设上限会拖慢大页。
#: **按条数从大到小挑**（见 `_intersection_list_candidates`）：按文档顺序取前 N 组，
#: 预算会被导航栏/侧栏那些小组吃光，真正的条目容器反而算不到（实测踩过）。
_INTERSECTION_MAX_GROUPS = 30


def _classes_of(el, limit: int = _MAX_CLASSES) -> List[str]:
    """元素的**可用** class：剔黑名单与不安全字符，语义类排在工具类前面。"""
    raw = el.get("class") or [] if el is not None else []
    if isinstance(raw, str):
        raw = raw.split()
    out: List[str] = []
    for c in raw:
        c = str(c)
        if not c or c in out:
            continue
        if not _SAFE_CLASS_RE.match(c) or _BLACKLIST_CLASS_RE.match(c):
            continue
        out.append(c)
    # 语义类优先（稳定排序：同类内保持原顺序）
    out.sort(key=lambda c: 1 if any(c.startswith(p) for p in _UTILITY_PREFIXES) else 0)
    return out[:limit]


def _sibling_pair(el1, el2):
    """两个元素归到**同一父级下的分叉子节点**；没有共同父级返回 None。

    不是兄弟时用 LCA：两个元素各自往上的路径第一次分叉处。
    """
    if el1 is el2:
        return None
    if el1.parent is not None and el1.parent is el2.parent:
        return el1, el2
    p1, p2 = [], []
    cur = el1
    while cur is not None and getattr(cur, "name", None):
        p1.append(cur)
        cur = cur.parent
    cur = el2
    while cur is not None and getattr(cur, "name", None):
        p2.append(cur)
        cur = cur.parent
    i, j = len(p1) - 1, len(p2) - 1
    lca = None
    while i >= 0 and j >= 0 and p1[i] is p2[j]:
        lca = p1[i]
        i -= 1
        j -= 1
    if lca is None or i < 0 or j < 0:
        return None
    return p1[i], p2[j]


def _ancestor_path(el) -> str:
    """祖先链 `a > b > c`：id 优先，否则取前两个有效 class（与上游同义）。

    **到文档根就停**：bs4 的根节点 `name` 是 `[document]`，它不是标签——
    写进 CSS 是非法选择器（`soup.select` 会抛），而失败后算法会退回「纯条目选择器」，
    结果是「有祖先锚点的规则」静默变成通用规则（实测踩过）。
    """
    parts: List[str] = []
    cur = el
    while cur is not None and getattr(cur, "name", None):
        name = str(cur.name)
        if name.startswith("[") or name in ("body", "html"):
            break
        el_id = str(cur.get("id") or "")
        if el_id and _SAFE_CLASS_RE.match(el_id):
            parts.insert(0, "%s#%s" % (name, el_id))
        else:
            parts.insert(0, name + "".join("." + c for c in _classes_of(cur, 2)))
        cur = cur.parent
    return " > ".join(parts)


def intersection_selector(el1, el2, soup, allow_tag_only: bool = False):
    """两条同类条目 → 一个可复用的列表容器选择器；推不出返回 ``(None, 原因)``。

    四个判据（缺一条就可能给错）：
      1. 两条归到同一父级（`_sibling_pair`，含 LCA）；
      2. 公共 class 作条目选择器，祖先链用 ` > ` 子代组合——**不用后代空格**，
         否则 `.row li` 会把别的列表一起选进来；
      3. 选择器必须命中 >1 且**同时包含这两条**（不是「命中数看着对」）；
      4. 默认不接受「纯标签」退底（那对候选来说只是噪音）；显式点选时可以放开。
    """
    pair = _sibling_pair(el1, el2)
    if not pair:
        return None, "没有共同父级"
    a, b = pair
    if a.name != b.name:
        return None, "标签不同"
    parent = a.parent
    if (parent is None or parent is not b.parent
            or str(parent.name) in ("body", "html", "[document]")):
        return None, "父级不可用"
    common = [c for c in _classes_of(a) if c in _classes_of(b)]
    item = a.name + "".join("." + c for c in common)
    anc = _ancestor_path(parent)
    candidates = ([anc + " > " + item] if anc else []) + ([item] if common else [])
    if allow_tag_only:
        candidates.append(a.name)
    for rule in candidates:
        try:
            matches = soup.select(rule)
        except Exception:
            continue
        if len(matches) > 1 and a in matches and b in matches:
            return rule, ""
    return None, "候选没能同时命中两条"


def _intersection_list_candidates(soup, limit: int) -> list:
    """从「同父同形的兄弟组」里取两条，让交集算法反推容器选择器。"""
    groups = []
    for parent in soup.select("ul, ol, div, section"):
        by_key = {}
        for child in parent.find_all(recursive=False):
            key = (str(child.name or "").lower(), tuple(sorted(_classes_of(child))))
            by_key.setdefault(key, []).append(child)
        for items in by_key.values():
            if len(items) >= _LIST_MIN_ITEMS:
                groups.append(items)
    # 条目多的组优先：那更可能是「书目/章节列表」，而导航/侧栏的小组排在后面（预算有限）
    groups.sort(key=len, reverse=True)
    out = {}
    for items in groups[:_INTERSECTION_MAX_GROUPS]:
        rule, _why = intersection_selector(items[0], items[1], soup)
        if not rule:
            continue
        try:
            hits = len(soup.select(rule))
        except Exception:
            continue
        if hits < _LIST_MIN_ITEMS:
            continue
        old = out.get(rule)
        if old is None or hits > old["count"]:
            # `precise`：规则由**两条真实条目**推出并验证过（含子代组合与祖先锚点），
            # 排序时优先——实测 top-1 正确率 5/8 → 6/8（见 `_list_candidates` 末尾）。
            out[rule] = {"rule": rule, "kind": "list", "count": hits,
                         "samples": [], "precise": True, **_measure(soup, [])}
    return sorted(out.values(), key=lambda c: -(c["count"] or 0))[:limit]


def _looks_like_target(href: str) -> bool:
    h = str(href or "")
    if not h or h.startswith("#") or h.startswith("javascript:"):
        return False
    if _TARGET_RE.search(h) or _HTML_RE.search(h):
        return True
    return len([p for p in h.split("/") if p]) >= 2


def _first_class(el) -> str:
    # Legado 的 class 选择器是**单类**匹配，多类拼一起会选不中——只取第一个。
    # **但只取能写进规则的**：带 `:` 的 Tailwind 变体类（`md:grid-cols-6`）写进 CSS
    # 后 jsoup 解析不了（实测现状 top-1 里就有一条 `.md:grid-cols-6 .pb-2` 跑不动）；
    # 框架/动效类（`css-*` / `Mui*`）一改版就失效。
    if el is None:
        return ""
    classes = el.get("class")
    if not classes:
        return ""
    parts = classes.split() if isinstance(classes, str) else [c for t in classes for c in str(t).split()]
    for c in parts:
        if _SAFE_CLASS_RE.match(c) and not _BLACKLIST_CLASS_RE.match(c):
            return c
    return ""


#: 行内/短语标签：它们不是「列表条目」。末段是它们的候选基本是噪声——实测
#: `.content br` 引擎直接跑不动、`.content b` 命中一堆加粗文字。
_INLINE_TAGS = frozenset((
    "br", "b", "i", "em", "strong", "span", "img", "a", "font",
    "small", "label", "sup", "sub", "u", "s",
))


def _inline_tail(rule: str) -> bool:
    """规则末段是不是**行内标签**。

    判据是「末段无 class/id **且**标签是行内标签」——不能只用「末段无 class」：
    `ul#listbody > li` 是合法容器，末段就是裸 `li`。
    """
    tail = str(rule or "").split(">")[-1].strip()
    if " " in tail:
        tail = tail.split()[-1]
    if "." in tail or "#" in tail:
        return False
    tag = tail.split(".")[0].split("#")[0].lower()
    return tag in _INLINE_TAGS


def _measure(soup, values) -> dict:
    vals = [str(v).strip() for v in values if str(v or "").strip()]
    uniq = len(set(vals))
    links = len(soup.select("a[href]")) or 1
    return {"hits": len(vals), "uniq": uniq, "ratio": len(vals) / links}


def _samples(values, good=None):
    """前几个示例值；link 族优先给「像目标」的那些——样本是给用户认的。"""
    vals = [str(v or "").strip() for v in values if str(v or "").strip()]
    if good is not None:
        prefer = [v for v in vals if _looks_like_target(v)][:3]
        if prefer:
            return prefer
    return vals[:_SAMPLE_COUNT]


def _link_candidates(soup, limit):
    # 按规则分组收 href：自己的类 + 父容器类（Legado 里最常见的详情/章节写法）
    groups = {}

    def add(rule, value):
        if rule and value:
            groups.setdefault(rule, []).append(str(value))

    anchors = soup.select("a[href]")
    for a in anchors:
        own = _first_class(a)
        if own:
            add(".%s@href" % own, a.get("href"))
        pcls = _first_class(a.parent)
        if pcls:
            add(".%s@tag.a@href" % pcls, a.get("href"))
    # 兜底：全部链接——条数会很夸张，但能让用户看出"页面里到底有多少链接"。
    # （前端那份只收了第一个锚点，count 恒为 1，与本意相反；下沉时按本意修正）
    for a in anchors:
        add("tag.a@href", a.get("href"))

    out = []
    for rule, hrefs in groups.items():
        good = sum(1 for h in hrefs if _looks_like_target(h))
        m = _measure(soup, hrefs)
        out.append({"rule": rule, "kind": "link", "count": len(hrefs),
                    "samples": _samples(hrefs, good=good), **m,
                    "_good": good})
    # 像目标的越多越靠前；同分时条数少的更聚焦
    out.sort(key=lambda c: (-c.pop("_good"), c["count"]))
    return out[:limit]


def _media_candidates(soup, limit):
    groups = {}

    def add(rule, value):
        value = str(value or "").strip()
        if rule and value:      # `<img src="">` 是 JS 注入留下的空占位
            groups.setdefault(rule, []).append(value)

    for img in soup.select("img"):
        for attr in _MEDIA_ATTRS:
            own = _first_class(img)
            if own:
                add(".%s@%s" % (own, attr), img.get(attr))
            pcls = _first_class(img.parent)
            if pcls:
                add(".%s@tag.img@%s" % (pcls, attr), img.get(attr))
            add("tag.img@%s" % attr, img.get(attr))

    out = []
    for rule, values in groups.items():
        m = _measure(soup, values)
        out.append({"rule": rule, "kind": "media", "count": len(values),
                    "samples": _samples(values), **m})
    # 图址给得最多的规则最可能是真列表
    out.sort(key=lambda c: -c["count"])
    return out[:limit]


def _text_candidates(soup, limit):
    # 正文块 = 纯文字最多、且标签里有 class 的那些——"正文提取"最经典的做法，
    # 也让用户一眼认出哪块是正文。同一 class 会出现多次（嵌套/多块），按规则
    # 归组后取文字最多的几个
    groups = {}   # rule → [每块的压缩前文本（strip 后）]
    for el in soup.select("div, article, section, td, p"):
        cls = _first_class(el)
        if not cls:
            continue
        text = re.sub(r"\s+", "", el.get_text() or "")
        if len(text) < _TEXT_MIN_CHARS:
            continue
        collapsed = re.sub(r"\s+", " ", el.get_text() or "").strip()
        groups.setdefault(".%s@text" % cls, []).append(collapsed)

    out = []
    for rule, blocks in groups.items():
        total = sum(len(re.sub(r"\s+", "", b)) for b in blocks)
        m = _measure(soup, blocks)
        out.append({"rule": rule, "kind": "text", "count": total,
                    "samples": [b[:60] for b in blocks[:_SAMPLE_COUNT]], **m})
    out.sort(key=lambda c: -c["count"])
    return out[:limit]


def _list_candidates(soup, limit):
    # 书目列表 = 「同一个父节点下、同标签同类名的一批兄弟」。规则写成 `.父类 子标签`
    groups = {}   # rule → 最多的一次出现数
    for parent in soup.select("ul, ol, div, section"):
        pcls = _first_class(parent)
        if not pcls:
            continue
        by_child = {}
        for child in parent.find_all(recursive=False):
            key = (str(child.name or "").lower(), _first_class(child))
            by_child[key] = by_child.get(key, 0) + 1
        for (tag, cls), n in by_child.items():
            if n < _LIST_MIN_ITEMS:
                continue
            rule = ".%s .%s" % (pcls, cls) if cls else ".%s %s" % (pcls, tag)
            groups[rule] = max(groups.get(rule, 0), n)

    out = []
    for rule, n in groups.items():
        m = _measure(soup, [])
        out.append({"rule": rule, "kind": "list", "count": n,
                    "samples": [], **m})
    # 交集算法的候选**并进同一份结果**（同一条规则取命中多的那份）：
    # 两种来源回答的是同一个问题，分成两摊会让调用方多写一遍去重与排序。
    merged = {c["rule"]: c for c in out}
    for c in _intersection_list_candidates(soup, limit):
        old = merged.get(c["rule"])
        if old is None:
            merged[c["rule"]] = c
            continue
        # 同一条规则两族都产出：条数取大的，来源记为精确（排序用）
        if (c.get("count") or 0) > (old.get("count") or 0):
            old["count"] = c["count"]
        old["precise"] = True
    # 末段是行内标签的候选直接丢：实测 `.content br` 引擎跑不动、`.content b` 选错
    out = [c for c in merged.values() if not _inline_tail(c["rule"])]
    # 排序：**精确来源优先**，同来源按命中条数。实测 top-1 正确率 5/8 → 6/8。
    # 再往上不是排序能解决的（「哪一组才是书目列表」只有引擎阶段验收能裁决），别在这加权重。
    out.sort(key=lambda c: (0 if c.get("precise") else 1, -(c.get("count") or 0)))
    return out[:limit]


def find_candidates(html: str, kind: str, limit: int = 6) -> list:
    """找候选。页面解析失败或没有候选时返回**空数组——空数组是个结论**
    （页面上确实没有），由调用方连同诊断一起展示，不要在这里编一个默认规则。

    ``kind`` 不在 :data:`KINDS` 里抛 ``ValueError``（调用方转 400，原因走到
    用户眼前——AGENTS #4）。
    """
    kind = str(kind or "").strip()
    if kind not in KINDS:
        raise ValueError("未知的候选类型：%s（只能是 %s）" % (kind or "未提供", " / ".join(KINDS)))
    limit = max(1, min(int(limit or 6), 20))
    soup = make_soup(html or "")
    run = {"link": _link_candidates, "media": _media_candidates,
           "text": _text_candidates, "list": _list_candidates}[kind]
    return run(soup, limit)


# ---------------------------------------------------------------- 取「候选能取到什么」

#: 带 class 的文本块：与 `_text_candidates` 的取样范围一致（正文/书名这类都要过 class）
_TEXT_TAGS = ("div", "article", "section", "td", "p", "h1", "h2", "h3", "h4", "span", "a")
#: 单个取值最多留多少字符。**在取样时就截断**，而不是收集完再筛：
#: 正文页上一段就是上万字符（实测 11200），不截断的话收集阶段会为几百个元素
#: 各materialize 一份全文再丢掉（白付内存与时间）；而这一层只用来比对
#: 「样子像不像 App 取到的值」，200 字符早已过量（真正的值都比这短）。
_VALUE_MAX_CHARS = 200


def _elem_values(el) -> List[str]:
    """一个元素身上**可能被规则取到**的值：自身文本、href、title，以及直接子元素的对应值。

    子元素那一层要收，是因为列表步的候选是**容器**（`.list .item`），而 App 在列表步
    取到的是**条目里的书名**——不收子元素，列表候选就永远拿不出可比的值。
    """
    out = [_squeeze(el.get_text())[:_VALUE_MAX_CHARS],
           str(el.get("href") or "").strip(), str(el.get("title") or "").strip()]
    for child in el.find_all(True):
        out.append(_squeeze(child.get_text())[:_VALUE_MAX_CHARS])
        out.append(str(child.get("href") or "").strip())
        out.append(str(child.get("title") or "").strip())
    return [v for v in out if v]


def _squeeze(text) -> str:
    """连续空白折成一个空格（比对用的值不需要保留排版）。"""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _collect(soup, kind: str) -> List[str]:
    """把页面上**同族**的取值收成一个集合（候选能取到的值必然是它的子集）。

    这里不解释规则文本——候选本来就是按这些值分组造出来的（见上面各 family），
    所以「候选能取到什么」与「页面上有什么」是同一份材料，不需要第二套规则解释器。
    """
    if kind == "link":
        return [str(a.get("href") or "").strip() for a in soup.select("a[href]")]
    if kind == "media":
        out = []
        for img in soup.select("img"):
            if _first_class(img):
                out += [str(img.get(attr) or "").strip() for attr in _MEDIA_ATTRS]
        return [v for v in out if v]
    if kind == "list":
        return [v for el in soup.select("ul, ol, div, section") for v in _elem_values(el)]
    out = []
    for el in soup.select(", ".join(_TEXT_TAGS)):
        if not _first_class(el):
            continue
        out += _elem_values(el)
    return [v for v in out if v]


def sample_values(html: str, kind: str, app_values, limit: int = 300) -> List[str]:
    """页面上**像 App 实测值**的那些值——免费初筛的比对基准。

    这是「取候选的值」的**唯一一份**实现（造候选时用的就是同一套取值口径），所以
    免费初筛不必再写一个规则解释器。找不到就返回空列表：调用方要把它读成
    「这一页上比不了」，**不是**「候选取不到值」（AGENTS #4）。
    """
    kind = str(kind or "").strip()
    if kind not in KINDS:
        return []
    wanted = [_squeeze(v).replace(" ", "") for v in (app_values or [])]
    wanted = [w for w in wanted if len(w) >= 2][:limit]
    if not wanted:
        return []
    out = []
    for value in _collect(make_soup(html or ""), kind):
        norm = re.sub(r"\s+", "", value)
        if any(w == norm or w in norm or norm in w for w in wanted):
            out.append(value)
        if len(out) >= limit:
            break
    return out
