# -*- coding: utf-8 -*-
"""图片地址能力探测（ProbeFact）：地址形态 x 请求头，三态；只作事实、不作判据。"""
from __future__ import annotations

import base64
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from core.request_conditions import INTERESTING_HEADERS
from core.request_context import ProbeFact, SourceProbe

Transport = Callable[[str, Dict[str, str], int], Tuple[int, str, int]]


def _origin(url: str) -> str:
    parts = urlsplit(str(url or ""))
    if parts.scheme and parts.netloc:
        return "%s://%s" % (parts.scheme, parts.netloc)
    return ""


def _b64_tail(url: str) -> Optional[str]:
    tail = str(url or "").rstrip("/").split("/")[-1]
    if len(tail) < 16:
        return None
    try:
        pad = "=" * (-len(tail) % 4)
        raw = base64.urlsafe_b64decode(tail + pad)
        text = raw.decode("utf-8", "strict")
    except Exception:
        return None
    return text if text.startswith("/") else None


def _forms(url: str) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    seen = set()

    def add(name: str, value: str) -> None:
        value = str(value or "").strip()
        if value and value not in seen:
            seen.add(value)
            out.append((name, value))

    add("raw", url)
    decoded = _b64_tail(url)
    if decoded:
        add("decoded", _origin(url) + decoded)
    return out


def _header_case(name: str) -> str:
    """词表里是小写（抓包比对用大小写不敏感），真实请求用常见写法。"""
    return "-".join(part.capitalize() for part in str(name).split("-"))


def _header_candidates(headers: Optional[Dict[str, str]], base_url: str,
                       site_url: str = "") -> List[Tuple[str, Dict[str, str]]]:
    """候选请求头组合：**每个都用真实请求验证**（通了才写回），不是盲猜。

    词表与请求条件的抓包候选共用 `core.request_conditions.INTERESTING_HEADERS`：
    两处各列一份，改一边另一边会静默漏探。基线永远先试：通了就说明源不缺头。"""
    base = {str(k): str(v) for k, v in (headers or {}).items()}
    site = str(site_url or "").rstrip("/")
    page = str(base_url or "").strip()
    origin = _origin(page or site)
    # 词（小写）→ [(证据里的名字, 值)]。referer 有两个值：站点根优先（防盗链
    # 通常只认首页），页面地址作备选。
    values: Dict[str, List[Tuple[str, str]]] = {
        "referer": ([("referer_site", site + "/")] if site else [])
                   + ([("referer_page", page)] if page else []),
        "origin": [("origin", origin)] if origin else [],
        "x-requested-with": [("xhr", "XMLHttpRequest")],
        "accept-language": [("lang", "zh-CN,zh;q=0.9,en;q=0.8")],
    }
    combos: List[Tuple[str, Dict[str, str]]] = [("source", dict(base))]
    for key in INTERESTING_HEADERS:
        for name, value in values.get(key, []):
            combos.append((name, {**base, _header_case(key): value}))
    if ({"referer", "origin"} <= set(INTERESTING_HEADERS) and site and origin):
        combos.append(("referer_origin", {**base, "Referer": site + "/", "Origin": origin}))
    seen = set()
    out = []
    for name, h in combos:
        key = tuple(sorted(h.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append((name, h))
    return out


def _default_fetch(url: str, headers: Dict[str, str], timeout: int,
                   proxy: str = "") -> Tuple[int, str, int]:
    req = urllib.request.Request(url, headers=dict(headers or {}))
    try:
        if proxy:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            resp_cm = opener.open(req, timeout=timeout)
        else:
            resp_cm = urllib.request.urlopen(req, timeout=timeout)
        with resp_cm as resp:
            data = resp.read(2048)
            return int(getattr(resp, "status", 200) or 200), str(resp.headers.get("Content-Type", "")), len(data)
    except urllib.error.HTTPError as exc:
        return int(exc.code or 0), str((exc.headers or {}).get("Content-Type", "")), 0
    except Exception:
        return 0, "", 0


#: 默认 transport 的短缓存：同一图地址/头在 2 分钟内不重复打（探测发生在 AI 任务里）。
_FETCH_CACHE: Dict[tuple, tuple] = {}
_FETCH_CACHE_TTL = 120.0
_FETCH_CACHE_LOCK = threading.Lock()


def _default_fetch_cached(url: str, headers: Dict[str, str], timeout: int,
                          proxy: str, force: bool = False) -> Tuple[int, str, int]:
    key = (str(proxy or ""), str(url or ""), tuple(sorted((str(k), str(v)) for k, v in (headers or {}).items())))
    now = time.monotonic()
    if not force:
        with _FETCH_CACHE_LOCK:
            hit = _FETCH_CACHE.get(key)
        if hit and now - hit[0] < _FETCH_CACHE_TTL:
            return hit[1]
    out = _default_fetch(url, headers, timeout, proxy=proxy)
    # 只缓存“可用图”：403/超时缓存住会让「重新检查」永远读到旧结论
    if _is_image_ok(*out):
        with _FETCH_CACHE_LOCK:
            _FETCH_CACHE[key] = (now, out)
            if len(_FETCH_CACHE) > 512:
                _FETCH_CACHE.clear()
    return out


def _is_image_ok(status: int, ctype: str, size: int) -> bool:
    if not (200 <= int(status or 0) < 300) or int(size or 0) <= 0:
        return False
    text = str(ctype or "").lower()
    return (not text) or ("image" in text) or text.startswith("application/octet-stream")


#: 探测策略：代表图试完「形态 × 头」的全部组合，选中的组合再对第二张图复验。
#: **不设总额预算**——候选变多时总额会先把第二张样本饿死，等于用一张图冒充源级结论。
#: 请求数由候选数决定（形态 ≤2、词表固定），单请求 4 秒、并发 4。
SAMPLE = 2
TIMEOUT = 4
MAX_WORKERS = 4


def _fetch_all(tasks: List[Tuple[str, str, str, Dict[str, str]]],
               transport: Transport):
    def _one(item):
        form, url, header_name, h = item
        return item, transport(url, h, TIMEOUT)

    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(tasks))) as pool:
        return list(pool.map(_one, tasks))


def _row(item: Tuple[str, str, str, Dict[str, str]], status, ctype, size) -> Dict[str, Any]:
    form, url, header_name, _h = item
    return {"form": form, "header": header_name, "url": url[:160],
            "status": int(status or 0), "content_type": str(ctype or "")[:40],
            "size": int(size or 0), "ok": bool(_is_image_ok(status, ctype, size))}


def probe_images(urls: List[str], *, base_url: str = "", site_url: str = "",
                 headers: Optional[Dict[str, str]] = None,
                 fetch: Optional[Transport] = None, proxy: str = "",
                 force: bool = False) -> ProbeFact:
    values = [str(u).strip() for u in (urls or []) if str(u).strip()]
    if not values:
        return ProbeFact(verdict="absent", note="没有图片地址")
    transport = fetch or (lambda u, h, t: _default_fetch_cached(u, h, t, proxy, force))
    uniq: List[str] = []
    seen = set()
    for u in values:
        if u in seen:
            continue
        seen.add(u)
        uniq.append(u)
    base = {str(k): str(v) for k, v in (headers or {}).items()}
    sample = uniq[:SAMPLE]
    representative = sample[0]
    # 第一段：一张代表图跑完全部组合。选中项优先出现在证据里（probe_source_images
    # 只保留前几条，结论行不能因为排在最后而看不见）。
    tasks = [(form, url, header_name, h)
             for form, url in _forms(representative)
             for header_name, h in _header_candidates(headers, base_url, site_url)]
    evidence: List[Dict[str, Any]] = []
    usable = None
    saw_2xx = False
    for item, (status, ctype, size) in _fetch_all(tasks, transport):
        row = _row(item, status, ctype, size)
        saw_2xx = saw_2xx or 200 <= row["status"] < 300
        evidence.append(row)
        if row["ok"] and usable is None:
            form, _url, header_name, h = item
            usable = {"form": form, "header_name": header_name,
                      "headers": {k: v for k, v in h.items()
                                  if str(base.get(k, "")) != str(v)},
                      "full_headers": h, "row": row}
    if usable:
        win = usable.pop("row")
        evidence = [win] + [row for row in evidence if row is not win]
        # 第二段：同一组合换第二张图复验。只在第一张图可用、第二张不通过，说明
        # 这个头不是源级缺的——写回源会让别的图带着一个假条件。
        if len(sample) > 1:
            second = sample[1]
            forms = dict(_forms(second))
            if usable["form"] in forms:
                verify_url, verify_form = forms[usable["form"]], usable["form"]
            else:
                verify_url, verify_form = second, "raw"
            status, ctype, size = transport(verify_url, usable["full_headers"], TIMEOUT)
            row = _row((verify_form, verify_url, usable["header_name"],
                        usable["full_headers"]), status, ctype, size)
            if len(evidence) >= 12:
                evidence = evidence[:11]
            evidence.append(row)
            if not row["ok"]:
                return ProbeFact(
                    verdict="unverifiable", evidence=evidence[:12],
                    note="同一组请求头只在第一张图可用，第二张不通过：不判源级缺头")
        return ProbeFact(verdict="usable",
                         required_header=usable["headers"], evidence=evidence[:12],
                         note="%s 形态 + %s 头可加载" % (
                             usable["form"], usable["header_name"]))
    if saw_2xx:
        return ProbeFact(verdict="unverifiable", evidence=evidence[:12],
                         note="返回 2xx 但不是图片内容，无法判定")
    return ProbeFact(verdict="unverifiable", evidence=evidence[:12],
                     note="本机全部打不开（可能防盗链/签名过期），不判规则失败")


#: 源级探测的唯一入口：API 与 AI 链都从这儿走（page/site/header/proxy/合并只写一遍）。
def probe_source_images(source: Dict[str, Any], urls: List[str], page_url: str = "", *,
                        force: bool = False, facts: Optional[Dict[str, Any]] = None) -> SourceProbe:
    from core.fetch import merge_header_text
    from core.proxy_policy import proxy_for_source
    from core.request_context import request_headers
    from core.urls import RuleCarrier

    source = source if isinstance(source, dict) else {}
    # 每个地址**自己的**基线：源级 header + 缺省 UA + 该地址选项里的 headers。
    # 图片级 Referer 就写在地址选项里，基线不认它，就会把「已经写好的头」当成还缺。
    groups: Dict[tuple, Dict[str, Any]] = {}
    for raw in (urls or []):
        bare = RuleCarrier.parse(str(raw or ""), strict=False).selector
        bare = str(bare).strip()
        if not bare:
            continue
        baseline = request_headers(source, str(raw))
        key = tuple(sorted(baseline.items()))
        group = groups.setdefault(key, {"headers": baseline, "urls": []})
        if bare not in group["urls"]:
            group["urls"].append(bare)
    page = RuleCarrier.parse(str(page_url or source.get("bookSourceUrl") or ""), strict=False).selector
    site = str(source.get("bookSourceUrl") or "")
    fetch = (facts or {}).get("image_fetch") if isinstance(facts, dict) else None
    proxy = "" if fetch is not None else str(proxy_for_source(source) or "")

    required: Dict[str, str] = {}
    evidence: List[Dict[str, Any]] = []
    verdicts: List[str] = []
    notes: List[str] = []
    for group in list(groups.values())[:3]:
        fact = probe_images(group["urls"][:6], base_url=page, site_url=site,
                            headers=group["headers"], fetch=fetch,
                            proxy=proxy, force=force)
        verdicts.append(fact.verdict)
        evidence.extend(fact.evidence[:6])
        if fact.note:
            notes.append(fact.note)
        if fact.verdict != "usable":
            continue
        # 只报**差量**：这个地址基线本来就有的头不算「还需要它」。
        for k, v in fact.required_header.items():
            if str(group["headers"].get(k, "")) != str(v):
                required.setdefault(k, v)

    verdict = ("usable" if "usable" in verdicts else
               "unverifiable" if "unverifiable" in verdicts else "absent")
    fact = ProbeFact(verdict=verdict, required_header=required,
                     evidence=evidence[:12], note=notes[0] if notes else "")
    merged, why = (merge_header_text(source.get("header"), required)
                   if (verdict == "usable" and required) else ("", ""))
    return SourceProbe(fact=fact, merged_header=merged, header_error=why)
