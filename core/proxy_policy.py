# -*- coding: utf-8 -*-
"""按源选代理：只在「代理可用 **且** 这个源需要走代理」时用它。

两个方向都踩过（都是生成链）：

  - 代理开着时，直连可达的源（松子漫画 / 云漫画）经代理反而取不到东西——
    表现为「生成链全失败、浏览器里却正常」；
  - 代理是死端口时（实测 2026-11-05 `127.0.0.1:7890` CLOSED），所有引擎请求
    `ConnectException`，整条链一次都跑不起来。

判据：

  1. **显式载荷**优先（调用点给了值就听它）；
  2. 源的健康判成「需翻墙」（群组里的 `需翻墙/被墙/🌐` → `Health.GFW`，判据与
     整理器共用 `infer_health_from_group`）时，**且**代理端口可连，才走代理；
  3. 其余（健康未定 / 代理不可用）走直连。

新源还没有健康，按直连走；若这一次真的传输层失败，`backend.jobs.generate_source_job._debug_once`
会拿代理再试一次（判据 :func:`transport_failure`）——不靠预知，靠结果自纠。
"""

from __future__ import annotations

import re
import socket
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

from core.models import Health
from core.organizer import infer_health_from_group
from core.settings_store import resolve_proxy


def proxy_mode() -> str:
    """用户选的代理策略（``network.proxy_mode``，见 ``settings_store.PROXY_MODES``）。"""
    from core.settings_store import load

    return str((load().get("network") or {}).get("proxy_mode") or "auto")

#: 代理可达性缓存时长。生成链每段都要调几次引擎，逐个探测会白白耗掉每次几毫秒，
#: 而代理状态变化本来就是分钟级的事。
_REACH_TTL_SEC = 30.0
#: 探测超时：够短，别把「代理挂了」拖成超时。
_REACH_TIMEOUT_SEC = 1.0

_REACH_CACHE: Dict[str, Tuple[bool, float]] = {}

#: 传输层失败的形态：用来在直连失败时拿代理再试一次。**不做主判据**（见模块 docstring）——
#: 它只回答「这次失败是不是网络层的」，不是「这个源该不该走代理」。
_TRANSPORT_RE = re.compile(
    r"connectexception|unknownhost|ssl|tls|proxyconnect|sockettimeout|"
    r"timeout|timed out|network|reset connection|connection refused|"
    r"connect failed", re.I)


def transport_failure(message: Any) -> bool:
    """这次失败是不是传输层的（而非规则/内容问题）。"""
    text = str(message or "")
    return bool(text) and bool(_TRANSPORT_RE.search(text))


def needs_proxy(source: Any) -> bool:
    """这个源的健康是否判成「需翻墙」。判据只有一份（`infer_health_from_group`）。"""
    if not isinstance(source, dict):
        return False
    group = str(source.get("bookSourceGroup")
                or source.get("group_name") or "").strip()
    return infer_health_from_group(group) == Health.GFW


def proxy_reachable(proxy: str, timeout: float = _REACH_TIMEOUT_SEC,
                    ttl: float = _REACH_TTL_SEC) -> bool:
    """代理端口能不能连上（TCP 层）。

    只探测端口，不做 CONNECT 协商——判断「会不会把请求打飞」这一条够用，
    而协商一次要多几百毫秒、还会把探测本身变成网络依赖。
    """
    text = str(proxy or "").strip()
    if not text:
        return False
    now = time.monotonic()
    cached = _REACH_CACHE.get(text)
    if cached and now - cached[1] < ttl:
        return cached[0]
    parts = urlsplit(text if "://" in text else "http://" + text)
    host = parts.hostname or ""
    port = parts.port or 80
    ok = False
    if host:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                ok = True
        except OSError:
            ok = False
    _REACH_CACHE[text] = (ok, now)
    return ok


def proxy_for_source(source: Any, payload_proxy: Any = "") -> str:
    """这个源跑引擎用哪个代理：显式载荷 > 需翻墙且代理可用 > 直连。

    **策略先判**（`network.proxy_mode`）：``off`` 一律不走——用户关掉代理就是
    全不走，不是「需要的时候还能偷偷用」。``auto`` 才继续看「这个源需不需要」。

    **不走代理不是「降级」**：走不走由策略与这个源的事实定，运行中不改主意。
    所以这里没有「发现不通就回退直连」那一层——端口不可用就是这次不走，
    界面上也不会说它走了。
    """
    text = str(payload_proxy or "").strip()
    if text:
        return text
    if proxy_mode() == "off":
        return ""
    if not needs_proxy(source):
        return ""
    proxy = resolve_proxy()
    if not proxy:
        return ""
    return proxy if proxy_reachable(proxy) else ""
