# -*- coding: utf-8 -*-
"""校验结论的只读复用判据：只复用“同一源、同一事实、同一引擎”的成功结论。"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.jvm_health import CACHE_VERSION, access_facts
from core.settings_store import DEPTH_CONTENT, DEPTH_SEARCH, DEPTH_TOC


VALIDATION_CACHE_TTL = 3600


@dataclass(frozen=True)
class CacheVerdict:
    hit: bool
    reason: str


_DEPTH = {"search": DEPTH_SEARCH, "toc": DEPTH_TOC, "content": DEPTH_CONTENT}


def _age_seconds(checked_at: str, now: float) -> Optional[float]:
    try:
        return max(0.0, now - time.mktime(time.strptime(str(checked_at), "%Y-%m-%d %H:%M:%S")))
    except (TypeError, ValueError):
        return None


def judge(check: Optional[Dict[str, Any]], *, source_fingerprint: str,
          params: Dict[str, Any], runtime_fingerprint: str,
          now: Optional[float] = None, ttl: Optional[int] = None,
          force: bool = False) -> CacheVerdict:
    """命中条件全部来自事实；任何字段缺失都按 miss 处理，不猜。"""
    if force:
        return CacheVerdict(False, "force")
    if not isinstance(check, dict):
        return CacheVerdict(False, "no_check")
    if check.get("health") != "ok":
        return CacheVerdict(False, "not_ok")
    if str(check.get("engine") or "") != "jvm":
        return CacheVerdict(False, "engine")
    if int(check.get("v") or 0) != CACHE_VERSION:
        return CacheVerdict(False, "cache_version")
    if not source_fingerprint or str(check.get("fingerprint") or "") != source_fingerprint:
        return CacheVerdict(False, "fingerprint")
    if not runtime_fingerprint or str(check.get("runtime_fingerprint") or "") != runtime_fingerprint:
        return CacheVerdict(False, "runtime_fingerprint")
    requested = _DEPTH.get(str((params or {}).get("depth") or "search"), DEPTH_SEARCH)
    if int(check.get("probe_depth") or 0) < requested:
        return CacheVerdict(False, "depth")
    if requested >= DEPTH_SEARCH and not bool(check.get("search_probed")):
        return CacheVerdict(False, "search_probed")
    facts = access_facts(check.get("attempts_json"))
    if facts.get("login_required"):
        return CacheVerdict(False, "login_required")
    route = str(facts.get("route") or "")
    if route == "proxy":
        if facts.get("proxy_required") != 1:
            return CacheVerdict(False, "proxy_fact")
        from core.proxy_policy import proxy_reachable
        from core.settings_store import resolve_proxy
        proxy = resolve_proxy()
        if not proxy or not proxy_reachable(proxy):
            return CacheVerdict(False, "proxy_unreachable")
    elif route == "direct":
        if facts.get("proxy_required") != 0:
            return CacheVerdict(False, "direct_fact")
    else:
        return CacheVerdict(False, "route")
    age = _age_seconds(str(check.get("checked_at") or ""), now if now is not None else time.time())
    if age is None:
        return CacheVerdict(False, "checked_at")
    limit = int(ttl if ttl is not None else VALIDATION_CACHE_TTL)
    if limit <= 0 or age > limit:
        return CacheVerdict(False, "ttl")
    return CacheVerdict(True, "ok")
