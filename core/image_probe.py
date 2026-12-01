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


def _header_combos(headers: Optional[Dict[str, str]], base_url: str,
                   site_url: str = "") -> List[Tuple[str, Dict[str, str]]]:
    # 基线 = App 真会发的头（源 header + 缺省 UA，见 `request_context.request_headers`）。
    # 第一组就试基线：它通了说明源不需要额外头，别再报「需要 User-Agent」。
    base = {str(k): str(v) for k, v in (headers or {}).items()}
    combos: List[Tuple[str, Dict[str, str]]] = [("source", dict(base))]
    # **站点根优先**：图片防盗链通常只认站点首页，不认具体章节页；页面地址只作备选
    site = str(site_url or "").rstrip("/")
    if site:
        combos.append(("referer_site", {**base, "Referer": site + "/"}))
    if base_url:
        combos.append(("referer_page", {**base, "Referer": str(base_url)}))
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


#: 探测预算：**策略常量，不是每次调用的入参**（换值改这里，别在调用点传）。
#: 抽样 2 张、单请求 4 秒、一次最多 8 个组合、并发 4——覆盖「同一张图 × 有无 Referer」
#: 的组合数，又不至于把一批图片拖成分钟级。
SAMPLE = 2
TIMEOUT = 4
BUDGET = 8
MAX_WORKERS = 4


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
    tasks: List[Tuple[str, str, str, Dict[str, str]]] = []
    for raw in uniq[: SAMPLE]:
        for form, url in _forms(raw):
            for header_name, h in _header_combos(headers, base_url, site_url):
                if len(tasks) >= BUDGET:
                    break
                tasks.append((form, url, header_name, h))
            if len(tasks) >= BUDGET:
                break

    def _one(item):
        form, url, header_name, h = item
        return item, transport(url, h, TIMEOUT)

    results = []
    if tasks:
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(tasks))) as pool:
            results = list(pool.map(_one, tasks))

    evidence: List[Dict[str, Any]] = []
    usable = None
    saw_2xx = False
    for (form, url, header_name, h), (status, ctype, size) in results:
        status = int(status or 0)
        size = int(size or 0)
        ok = _is_image_ok(status, ctype, size)
        if 200 <= status < 300:
            saw_2xx = True
        evidence.append({"form": form, "header": header_name, "url": url[:160],
                         "status": status, "content_type": str(ctype or "")[:40],
                         "size": size, "ok": bool(ok)})
        if ok and usable is None:
            extra = {k: v for k, v in h.items() if str(base.get(k, "")) != str(v)}
            usable = {"form": form, "header_name": header_name,
                      "headers": extra, "url": url}
    if usable:
        return ProbeFact(verdict="usable",
                         required_header=usable["headers"], evidence=evidence[:12],
                         note="%s 形态 + %s 头可加载" % (usable["form"], usable["header_name"]))
    if saw_2xx:
        return ProbeFact(verdict="unverifiable", evidence=evidence[:12],
                         note="返回 2xx 但不是图片内容，无法判定")
    return ProbeFact( verdict="unverifiable", evidence=evidence[:12],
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
