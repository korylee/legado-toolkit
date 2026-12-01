# -*- coding: utf-8 -*-
"""编码类正文的**确定性生成**：认形态、出规则，不需要模型。

两个形态都已引擎验证（2026-11-08）：

  - ``b64_list``：页面里有 `var X="<长 base64>"`，解码后是 `$分隔符$` 串起来的图片地址
    —— 实测 qwmh：6 张图、引擎 pass、判据 pass。
    —— 实测 cuimh：`params.images` 19 张图、引擎 pass、判据 pass。
  - ``dom_container``：正文图直接在 DOM 里，集中在某个容器下
    —— 实测 songzimanhua：`div.reader-pages@html`、引擎 pass、判据 pass。

**为什么不让模型写**：同页对比里「模型自由写 JS」172s、「模型填参数」14.5s，而本模块
在 Python 里算事实、模板出规则，耗时接近 0 且没有幻觉（cuimh 上模型把字段猜成
`params`/`|`，错的）。模型只在**认不出的形态**上回退（调用方负责）。

模板在运行时 `Object.keys(params)` 里挑「值是字符串数组且首项像 URL」的那个——
实测反例见 skill §四 场景 1 的 `chapter_images`，那只是某个站的写法。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from core.quality import IMAGE_CONTENT_MIN
from core.repair.dom import selector_for

#: `var X = "<长 base64>"`（`var` 可省；值里允许换行/空白）
_B64_VAR_RE = re.compile(
    r"""(?:var\s+|let\s+|const\s+)?([A-Za-z_$][\w$]*)\s*=\s*["']([A-Za-z0-9+/=\s]{200,})["']""",
    re.S)
#: 解码后地址之间的分隔符：`$qingtiandy$` 这类最典型
_SEP_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$")
_ABS_URL_RE = re.compile(r"^(?:https?:)?//", re.I)
#: 判定一个「像图片地址」的串：绝对/协议相对，或以图片后缀结尾
_MEDIA_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|avif)(?:\?|$)", re.I)

#: DOM 容器里**不像正文图**的地址/类名：封面、logo、头像、图标、推荐位、缩略图。
#: 不排除它们的话，「推荐位封面墙」会满足「≥2 张绝对图」而被当成正文。
_NOISE_IMG_RE = re.compile(
    r"cover|logo|avatar|icon|emoji|banner|recommend|thumb|qrcode|sprite"
    r"|(?:^|[_/-])small(?:[_./-]|$)", re.I)
#: 链到**别的书/章节详情页**的图 = 相关推荐封面，不是正文（实测 qwmh 详情页误判）
_BOOK_LINK_RE = re.compile(r"/(?:comic|book|manga|read|novel)/", re.I)

#: DOM 容器候选的标签（太宽会把整页 body 也算进来）
_DOM_TAGS_RE = re.compile(r"^(?:div|section|article|ul|ol|main)$", re.I)

#: 页面引用的脚本：静态 HTML 没图时，接口藏在它们里面
_SCRIPT_SRC_RE = re.compile(r"""<script[^>]*\bsrc\s*=\s*["']([^"']+)""", re.I)
#: JS 里「含 image 的接口路径」：形如 `/api/comic/image/${chapterId}`
_API_IMAGE_RE = re.compile(r"""['"`]([^'"`]*image[^'"`]*)['"`]""", re.I)
#: 响应里的图片地址（对 JSON 文本直接抓，不依赖键名）
_URL_IN_TEXT_RE = re.compile(r"""https?://[^"'\s,}\\]+?\.(?:jpe?g|png|webp|gif)""", re.I)


def detect_api_images(html: str, base_url: str, fetch_js=None,
                      max_js: int = 6) -> Optional[Dict[str, Any]]:
    """静态 HTML 没图时：从页面引用的 JS 里找「图片列表接口」，并**实调验证**。

    判据不是「看到 /api 就算」，而是：用页面的章节 id 实调一次，响应里真的有图片
    地址才认。实测 2026-11-08 猕猴桃漫画：`/api/comic/image/<章节id>?page=1&page_size=`
    返回 `{"data":{"images":[{"url":…}]}}`（裸调即可，无需请求头）。
    """
    if fetch_js is None:
        from core.fetch import fetch as fetch_js

    base = str(base_url or "").split("?")[0].split("#")[0]
    chapter_id = base.rsplit("/", 1)[-1]
    chapter_id = re.sub(r"\.(?:html?|php|shtml)$", "", chapter_id)
    if not chapter_id:
        return None
    origin = re.match(r"^(https?://[^/]+)", base)
    if not origin:
        return None
    origin = origin.group(1)

    srcs = _SCRIPT_SRC_RE.findall(str(html or ""))
    js_urls = []
    for src in srcs[:max_js]:
        if src.startswith("//"):
            js_urls.append("https:" + src)
        elif src.startswith("/"):
            js_urls.append(origin + src)
        elif src.startswith("http"):
            js_urls.append(src)
    for js_url in js_urls[:max_js]:
        try:
            js = str(fetch_js(js_url) or "")
        except Exception:
            continue
        if not js:
            continue
        for candidate in _API_IMAGE_RE.findall(js):
            path = candidate.split("?")[0]
            if "${" not in candidate and "+" not in candidate:
                continue
            # 只保留「含章节 id 插值」的路径段；其余插值一律当 id 占位
            path_tpl = re.sub(r"\$\{[^}]*\}|\{\{[^}]*\}\}", "{id}", path)
            if "{id}" not in path_tpl:
                continue
            query = "page=1&page_size=200" if "page_size" in candidate else ""
            api = origin + path_tpl.replace("{id}", chapter_id)
            if query:
                api += "?" + query
            try:
                body = str(fetch_js(api) or "")
            except Exception:
                continue
            urls = _URL_IN_TEXT_RE.findall(body)
            if len(urls) >= 2:
                return {"shape": "api_images", "path": path_tpl,
                        "query": query, "images": len(urls), "api": api}
    return None


def _api_images_rule(shape: Dict[str, Any]) -> str:
    path = str(shape.get("path") or "")
    query = str(shape.get("query") or "")
    q = ("('?" + query + "')") if query else "''"
    return (
        "@js:(function(){var u=String(baseUrl);var b=u.split('?')[0].split('#')[0];"
        "var id=b.substring(b.lastIndexOf('/')+1).replace(/\\.(?:html?|php|shtml)$/,'');"
        "var o0=b.substring(0,b.indexOf('/',8));"
        "var api=o0+'" + path + "'.replace('{id}',id)+" + q + ";"
        "var resp=String(java.ajax(api));"
        "var m=resp.match(/https?:\\/\\/[^\"'\\s,\\\\]+?\\.(?:jpe?g|png|webp|gif)/g);"
        "var seen=[];if(m){for(var i=0;i<m.length;i++){"
        "if(seen.indexOf(m[i])<0){seen.push(m[i])}}}"
        "var out=[];var qc=String.fromCharCode(34);"
        "for(var j=0;j<seen.length;j++){out.push('<img src='+qc+seen[j]+qc+'>')}"
        "return out.join(String.fromCharCode(10));})()"
    )


def _img_is_content(img) -> bool:
    """这张图算不算「正文图」：有绝对地址，且不是封面/图标/推荐位/缩略图。

    **链到别的书/详情页的图**也算推荐位（实测 qwmh 详情页的 `ul.col_3_1`）：
    只看最近一层 `<a>`，`href` 像书/章节路径且不是图片地址时排除。
    """
    for a in img.parents:
        if getattr(a, "name", None) == "a":
            href = str(a.get("href") or "").strip()
            if href and _BOOK_LINK_RE.search(href) and not _MEDIA_EXT_RE.search(href):
                return False
            break
    urls = [str(img.get("src") or ""), str(img.get("data-src") or ""),
            str(img.get("data-original") or "")]
    classes = " ".join(img.get("class") or []) if isinstance(img.get("class"), list) \
        else str(img.get("class") or "")
    for u in urls:
        u = u.strip()
        if not u.startswith(("http://", "https://")):
            continue
        if _NOISE_IMG_RE.search(u) or _NOISE_IMG_RE.search(classes):
            continue
        return True
    return False


def _short_text(el, n: int = 60) -> str:
    text = " ".join(el.get_text(" ", strip=True).split())
    return text[:n]


def _sample_urls(imgs, n: int = 3) -> List[str]:
    """图片节点的真实地址样例（优先惰性图的 `data-original`）。"""
    out: List[str] = []
    for img in imgs:
        for attr in ("data-original", "data-src", "src"):
            u = str(img.get(attr) or "").strip()
            if u.startswith(("http://", "https://")) and u not in out:
                out.append(u)
                break
        if len(out) >= n:
            break
    return out


def _sequential(urls: List[str]) -> bool:
    """样例图是不是**连续编号**的页面图（`1.jpg`、`2.jpg`…）——正文的强结构信号。"""
    from urllib.parse import urlsplit

    nums: List[int] = []
    for u in urls:
        name = urlsplit(u).path.rsplit("/", 1)[-1]
        m = re.search(r"(\d+)", name)
        if m:
            nums.append(int(m.group(1)))
    return len(nums) >= 2 and nums == list(range(nums[0], nums[0] + len(nums)))


def _lazy_ratio(imgs) -> float:
    if not imgs:
        return 0.0
    lazy = sum(1 for i in imgs if i.get("data-original") or i.get("data-src"))
    return lazy / len(imgs)


#: 懒加载图片属性的优先顺序（越靠前越优先）。
_LAZY_ATTRS = ("data-original", "data-src", "data-lazy-src")


def _dominant_lazy_attr(imgs) -> str:
    """正文图**过半**带真实绝对地址的懒加载属性；没有则返回空串。

    返回属性名时，正文规则按该属性直取（`容器@tag.img@<attr>`，产出裸地址行）；
    返回空串表示没有懒加载、走 `@html`。
    """
    n = len(imgs)
    if n < 2:
        return ""
    for attr in _LAZY_ATTRS:
        hit = sum(1 for i in imgs
                  if str(i.get(attr) or "").strip().startswith(("http://", "https://", "//")))
        if hit >= 2 and hit * 2 >= n:
            return attr
    return ""


def _dom_rule(sel: str, image_attr: str) -> str:
    """DOM 容器正文规则：有懒加载属性就按属性直取（裸地址行），否则 `@html`。"""
    return ("%s@tag.img@%s" % (sel, image_attr)) if image_attr else ("%s@html" % sel)


def _img_urls(imgs) -> frozenset:
    """图片集的指纹（每个 img 的优先地址）：父子容器包着同一组图时用它去重。"""
    out = set()
    for img in imgs:
        for attr in ("data-original", "data-src", "src"):
            u = str(img.get(attr) or "").strip()
            if u:
                out.add(u)
                break
    return frozenset(out)


def _first_img_url(imgs) -> str:
    for img in imgs or []:
        for attr in ("data-original", "data-src", "src"):
            u = str(img.get(attr) or "").strip()
            if u.startswith(("http://", "https://", "//")):
                return u
    return ""


def _is_repeated_image_wrapper(r: Dict[str, Any], raw: List[Dict[str, Any]]) -> bool:
    """父容器是不是「一组重复图片节点」的外壳。

    这正是页面布局与正文的区别：正文父容器包着一串同构的图片子节点（图 1、2、3…），
    而布局外壳包着的是不同区块。判据用图片地址的连续性 + 懒加载比例，不靠 class
    文案（不能因为叫 gift/promo 才排掉）。
    """
    children = [o for o in raw if o is not r
                and any(p is r["el"] for p in o["el"].parents)]
    if len(children) < 2:
        return False
    samples = [_first_img_url(o["imgs"]) for o in children]
    samples = [u for u in samples if u]
    if len(samples) >= 2 and _sequential(samples):
        return True
    # 非连续但整组都是懒加载图：也算重复图片列表（不少站用随机文件名）
    return _lazy_ratio(r["imgs"]) >= 0.8 and len(r["imgs"]) >= max(4, len(children))


def _content_candidate_score(r: Dict[str, Any]) -> Tuple[int, float, int, int]:
    urls = _sample_urls(r["imgs"], n=20)
    return (1 if _sequential(urls) else 0,
            round(_lazy_ratio(r["imgs"]), 2), len(r["imgs"]), -r["depth"])


def content_value_is_structural(value: str) -> bool:
    """当前规则取到的正文值，是否带足够的“正文图片结构”。

    `content` 的 App 实测值不能无条件当正确锚点：当前规则本身可能是错的
    （例如取到一个图片/卡片面板）。有图片时只认连续编号或高懒加载比例的图片集；
    纯文本正文没有图片，仍按有效值处理。
    """
    text = str(value or "")
    if "<img" not in text.lower():
        return True
    from core.html import make_soup
    soup = make_soup(text)
    imgs = [img for img in soup.find_all("img") if _img_is_content(img)]
    if len(imgs) < 2:
        return False
    urls = _sample_urls(imgs, n=20)
    return _sequential(urls) or _lazy_ratio(imgs) >= 0.8


def dom_containers(html: str, limit: int = 6) -> List[Dict[str, Any]]:
    """返回**所有**「像正文」的容器（带证据），不替调用方拍板。

    去掉「只是包着别的候选」的混合外壳：它里面含 ≥2 个候选，多半是整页布局块。
    排序只做提示（图数、深度），**选哪条由引擎验 + 调用方裁决**——实测 2026-11-08
    benzhu：礼物块 8 张图标比真章节 6 张还多，单靠「图最多」会选错。
    """
    from core.html import make_soup

    soup = make_soup(html)
    raw: List[Dict[str, Any]] = []
    for el in soup.find_all(True):
        if not _DOM_TAGS_RE.match(str(el.name or "")):
            continue
        imgs = [img for img in el.find_all("img") if _img_is_content(img)]
        if len(imgs) < IMAGE_CONTENT_MIN:
            continue
        sel = selector_for(el, soup)
        if not sel:
            continue
        raw.append({"el": el, "imgs": imgs, "sel": sel,
                    "depth": len(list(el.parents))})
    keep = []
    for r in raw:
        inner = sum(1 for o in raw
                    if o is not r and any(p is r["el"] for p in o["el"].parents))
        # 包着多个子候选的父级通常是布局外壳；但如果子候选是一串连续/懒加载的
        # 重复图片（正文页的 1.jpg、2.jpg…），父级才是真正的正文容器，不能丢。
        if inner >= 2 and not _is_repeated_image_wrapper(r, raw):
            continue
        keep.append(r)
    # 父子容器包着**同一组图**：只留更深的那层（外壳的 @html 会带上别的块）
    dedup = []
    for r in keep:
        key = _img_urls(r["imgs"])
        wrapped = any(o is not r and _img_urls(o["imgs"]) == key
                      and any(p is r["el"] for p in o["el"].parents) for o in keep)
        if wrapped:
            continue
        dedup.append(r)
    keep = dedup
    keep.sort(key=_content_candidate_score, reverse=True)
    out: List[Dict[str, Any]] = []
    for r in keep[:limit]:
        el, urls = r["el"], _sample_urls(r["imgs"])
        attr = _dominant_lazy_attr(r["imgs"])
        out.append({"shape": "dom_container", "selector": r["sel"],
                    "content": _dom_rule(r["sel"], attr),
                    "image_attr": attr,
                    "facts": {"images": len(r["imgs"]), "sample_urls": urls,
                              "classes": [str(el.get("id") or "")]
                              + list(el.get("class") or []),
                              "near_text": _short_text(el),
                              "sequential": _sequential(urls),
                              "lazy_ratio": round(_lazy_ratio(r["imgs"]), 2)}})
    return out


def _b64_decode(text: str) -> Optional[str]:
    raw = re.sub(r"\s+", "", text)
    raw += "=" * (-len(raw) % 4)
    try:
        return base64.b64decode(raw, validate=False).decode("utf-8", "ignore")
    except (binascii.Error, ValueError):
        return None


def _looks_like_url(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    return bool(_ABS_URL_RE.match(s) or _MEDIA_EXT_RE.search(s))


def _split_entries(decoded: str) -> Tuple[List[str], str]:
    """解码后的文本 → (地址列表, 分隔符)。分隔符认 `$xxx$` / 换行 / `|`。"""
    for sep in _SEP_RE.findall(decoded)[:1] + ["\n", "|"]:
        parts = [p.strip() for p in decoded.split(sep)]
        parts = [p for p in parts if p and _looks_like_url(p)]
        if len(parts) >= 2:
            return parts, sep
    return [], ""


def detect(html: str) -> Optional[Dict[str, Any]]:
    """认形态并给出事实；认不出返回 ``None``（调用方回退到模型那条路）。

    ``b64_list`` 只处理**绝对地址/协议相对**的列表：相对路径缺主机，硬拼会写错源，
    这类交给模型或人工（宁可不认，也不猜）。
    """
    text = str(html or "")
    for m in _B64_VAR_RE.finditer(text):
        name, payload = m.group(1), m.group(2)
        decoded = _b64_decode(payload)
        if not decoded:
            continue
        entries, sep = _split_entries(decoded)
        if not entries:
            continue
        if not any(_ABS_URL_RE.match(e) for e in entries):
            continue                     # 全是相对路径：没有主机，不猜
        return {"shape": "b64_list", "var": name, "sep": sep,
                "entries": len(entries)}
    got = dom_containers(text, limit=1)
    if got:
        return got[0]
    return None


def derive_content_from_result(text: str) -> str:
    """按 webJs 的**实际输出**派生 content 规则（不看站点，只看形状）。

    - 像 HTML（出现标签）/ 普通文本 → `@js:result`（webJs 已交最终正文）
    - 每行都是绝对/图片地址 → 返回空串：**不替 AI 包装**，A′ 据此判「webJs 没按
      契约产最终 `<img>` 正文」，让模型重写；硬编码包装正是旧的兜底债。
    """
    s = str(text or "")
    if re.search(r"<[a-zA-Z!/]", s):
        return "@js:result"
    lines = [x.strip() for x in s.splitlines() if x.strip()]
    if lines and all(_ABS_URL_RE.match(x) or _MEDIA_EXT_RE.search(x) for x in lines):
        return ""
    return "@js:result"


def _b64_list_rule(var: str, sep: str) -> str:
    # **按变量名定位、再找它后面第一个引号**：页面常写成 `var X = "…"`（带空格），
    # 按 `X="` 精确匹配会取不到（实测对拍时踩到）。
    # 引号判定用 `String.fromCharCode`，避免在 Python 字符串里转义 JS 引号。
    js = (
        "(function(){var h=String(result);var i=h.indexOf('" + var + "');"
        "if(i<0){return ''}"
        "var q=-1;for(var p=i;p>-1&&p<i+40;p++){var c=h.charAt(p);"
        "if(c==String.fromCharCode(34)||c==String.fromCharCode(39)){q=p;break}}"
        "if(q<0){return ''}"
        "var rest=h.slice(q+1);var e=rest.slice(0,rest.indexOf(h.charAt(q)));"
        "var d=String(java.base64Decode(e));var a=d.split('" + sep + "');var o=[];"
        "for(var k=0;k<a.length;k++){var s=a[k].trim();"
        "if(!s||s.charAt(0)=='$'){continue}"
        "if(s.indexOf('//')===0){s='https:'+s}"
        "o.push('<img src=\"'+s+'\">')}"
        "return o.join(String.fromCharCode(10));})()"
    )
    return "@js:" + js


#: `params` 对象的 webJs：运行时枚举键，挑「字符串数组且首项像 URL」的那个。
#: **不写死字段名**——cuimh 是 `images`，别的站是 `chapter_images`。



def _looks_like_url(value: str) -> bool:
    s = str(value or "").strip()
    return bool(_ABS_URL_RE.match(s) or _MEDIA_EXT_RE.search(s) or s.startswith("/"))


def _looks_like_b64(value: str) -> bool:
    s = str(value or "").strip()
    if len(s) < 16 or any(ch in s for ch in ("/", ":", ".")):
        return False
    return bool(re.match(r"^[A-Za-z0-9+/_=-]+$", s))


def detect_json_images(html: str) -> Optional[Dict[str, Any]]:
    """响应体是 JSON 时，找「值是图片地址数组」的键（确定性，不猜键名）。

    多个数组按（像不像真图、条数）取最强：空数组/非地址数组不参与；
    `images_base64` 为真且值是裸 base64 时记下 `images_hosts[0]`，规则用 host + "/" + 值。
    """
    try:
        data = json.loads(str(html or ""))
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    hosts = data.get("images_hosts") if isinstance(data.get("images_hosts"), list) else []
    host = str(hosts[0]) if hosts else ""
    raw_b64 = data.get("images_base64")
    b64 = raw_b64 if isinstance(raw_b64, bool) else str(raw_b64 or "").strip().lower() == "true"
    best = None
    for key, val in data.items():
        if key in ("images_hosts", "images_base64"):
            continue
        if not isinstance(val, list) or len(val) < IMAGE_CONTENT_MIN:
            continue
        strs = [str(x) for x in val if isinstance(x, str)]
        if len(strs) != len(val) or not strs:
            continue
        first = strs[0]
        if _looks_like_url(first):
            score = 2
        elif b64 and _looks_like_b64(first):
            score = 1
        else:
            continue
        cand = (score, len(strs), str(key), host)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best is None:
        return None
    score, n, key, host = best
    return {"shape": "json_images", "key": key, "n": n, "b64": score == 1, "host": host}


def detect_runtime_images(runtime: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """渲染后枚举的页面变量里，找「值是图片地址数组」的键 + 它所属的对象名。

    **对象名从 globals 的键清单反查**（浏览器里通常叫 params，但不写死）。找不到属主就不认——
    宁可回退模型，也不猜一个会跑出错的变量名（AGENTS #12）。
    """
    rt = runtime if isinstance(runtime, dict) else {}
    page_vars = rt.get("page_vars") if isinstance(rt.get("page_vars"), dict) else {}
    globals_ = rt.get("globals") if isinstance(rt.get("globals"), list) else []
    for key, rec in page_vars.items():
        if not isinstance(rec, dict):
            continue
        type_name = str(rec.get("type") or "").replace("[object ", "").rstrip("]").lower()
        n = rec.get("n")
        first = str(rec.get("first") or "")
        if type_name != "array" or not isinstance(n, int) or n < IMAGE_CONTENT_MIN:
            continue
        if not (_looks_like_url(first) or _looks_like_runtime_b64(first)):
            continue
        owner = ""
        for g in globals_:
            if isinstance(g, dict) and key in (g.get("keys") or []):
                owner = str(g.get("name") or "")
                break
        if owner:
            shape = "runtime_images" if _looks_like_url(first) else "runtime_b64_images"
            return {"shape": shape, "obj": owner, "key": str(key), "n": n}
    return None


def _json_images_rule(key: str, *, host: str = "", b64: bool = False) -> str:
    k = str(key).replace("'", "")
    if b64 and host:
        h = str(host).replace("'", "").replace('"', "").rstrip("/")
        return ("@js:(function(){var d=JSON.parse(String(result));var a=(d&&d['" + k + "'])||[];"
                "var o=[];var q=String.fromCharCode(34);"
                "for(var i=0;i<a.length;i++){o.push('<img src='+q+'" + h + "/'+a[i]+q+'>')}"
                "return o.join(String.fromCharCode(10));})()")
    return ("@js:(function(){var d=JSON.parse(String(result));var a=(d&&d['" + k + "'])||[];"
            "var o=[];var q=String.fromCharCode(34);"
            "for(var i=0;i<a.length;i++){o.push('<img src='+q+a[i]+q+'>')}"
            "return o.join(String.fromCharCode(10));})()")


def _runtime_images_webjs(obj: str, key: str) -> str:
    o = str(obj).replace("'", "")
    k = str(key).replace("'", "")
    return ("result = ((%s && %s['%s']) || []).map(function(u){"
            "var q=String.fromCharCode(34);return '<img src='+q+u+q+'>';}"
            ").join(String.fromCharCode(10));" % (o, o, k))


def _looks_like_runtime_b64(value: str) -> bool:
    """运行时数组里的 base64 可能含 `/`、`+`，不能套用静态地址列表的严格判据。"""
    s = str(value or "").strip()
    return len(s) >= 16 and bool(re.match(r"^[A-Za-z0-9+/_=-]+$", s))


def _runtime_b64_images_webjs(obj: str, key: str) -> str:
    o = str(obj).replace("'", "")
    k = str(key).replace("'", "")
    return ("result = ((%s && %s['%s']) || []).map(function(u){"
            "var q=String.fromCharCode(34);var s=String(java.base64Decode(u));"
            "return '<img src='+q+s+q+'>';}"
            ").join(String.fromCharCode(10));" % (o, o, k))


def candidates(html: str, base_url: str, fetch_js=None,
               runtime: Optional[Dict[str, Any]] = None,
               json_ok: bool = True) -> List[Dict[str, Any]]:
    """按优先级列正文候选，供调用方**逐条交给引擎验**。

    - 静态形态（b64 / params / DOM 容器）优先，纯本地判定；
    - 静态认不出时才做接口发现（会抓 JS、实调接口，慢一档）；
    - 空列表 = 认不出，调用方回退模型。

    返回 ``[{"shape", "content", "webJs", "why"}]``。加一种形态 = 在这里追加一条候选，
    调用方（`_fill_stage`）不用改分支——这是把「形态分支」换成「候选排序」的落点。
    """
    j = detect_json_images(html) if json_ok else None
    if j:
        rules = rule_for(j)
        return [{"shape": j["shape"], "content": rules["content"],
                 "webJs": rules.get("webJs") or "",
                 "why": "响应体 JSON 里发现图片数组（%s，%d 条），确定性生成" % (j["key"], j["n"])}]
    shape = detect(html)
    if shape and shape.get("shape") == "dom_container":
        # DOM 正文：返回**全部**候选（带证据），由调用方逐条验、必要时裁决。
        return dom_containers(html)
    if shape:
        rules = rule_for(shape)
        return [{"shape": shape["shape"], "content": rules["content"],
                 "webJs": rules.get("webJs") or "",
                 "why": "形态判定 %s，确定性生成" % shape["shape"]}]
    r = detect_runtime_images(runtime)
    if r:
        rules = rule_for(r)
        return [{"shape": r["shape"], "content": rules["content"],
                 "webJs": rules.get("webJs") or "",
                 "why": "渲染页变量 %s.%s 是图片数组，确定性生成" % (r["obj"], r["key"])}]
    api = detect_api_images(html, base_url, fetch_js=fetch_js)
    if api:
        rules = rule_for(api)
        return [{"shape": "api_images", "content": rules["content"], "webJs": "",
                 "why": "从页面 JS 发现图片接口并实调验证"}]
    return []


def rule_for(shape: Dict[str, Any]) -> Dict[str, str]:
    """形态事实 → 规则文本（``{content, webJs}``；没有 webJs 时为空串）。"""
    kind = str((shape or {}).get("shape") or "")
    if kind == "b64_list":
        return {"content": _b64_list_rule(str(shape["var"]), str(shape["sep"])),
                "webJs": ""}
    if kind == "dom_container":
        return {"content": _dom_rule(str(shape["selector"]), str(shape.get("image_attr") or "")),
                "webJs": ""}
    if kind == "json_images":
        return {"content": _json_images_rule(str(shape["key"]), host=str(shape.get("host") or ""),
                                              b64=bool(shape.get("b64"))), "webJs": ""}
    if kind in ("runtime_images", "runtime_b64_images"):
        fn = _runtime_b64_images_webjs if kind == "runtime_b64_images" else _runtime_images_webjs
        return {"content": "@js:result",
                "webJs": fn(str(shape["obj"]), str(shape["key"]))}
    if kind == "api_images":
        return {"content": _api_images_rule(shape), "webJs": ""}
    raise ValueError("未知形态：%s" % (kind or "未提供"))