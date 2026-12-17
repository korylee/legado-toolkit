# -*- coding: utf-8 -*-
"""JVM 调试：把「跑一次本机引擎调试链」收成可复用的模块。

**为什么单开一个模块**：这条链有两个消费方——CLI（`scripts/jvm_debug_run.py`）与后端
`POST /api/rules/jvm-debug`。参数拼装与产物解析各写一份就会漂，而漂的表现是「界面上跑
出来的和命令行跑出来的不一样」——排查时根本想不到是两份实现。

**返回体**（与前端结果契约同形）：`source/steps/pages/all_ok/events/error`（`source`
恒为 `"jvm"`）——前端抽屉与卡片直接消费（`core.debug_steps.build_steps`）。

**两条边界**：① `pages` 是 `fetch_debug_pages` **补抓**的（抽屉的「整页源码」需要整页 HTML；
而**规则命中的那块 DOM** 现在由本机引擎自己带回来——侧车里的 `matched_html`，见
`build_steps` 的 `matched` 参数）；② **不代用户登录**：登录态来自用户自己的浏览器 profile（`scripts/jvm_login.py` 预热一次）或 `cookie=`
手工给，这里只把它转发给 JVM 侧。
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import threading
import urllib.parse
import time
from collections.abc import Callable
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from core.debug_result import page_map

from core.debug_steps import (build_steps, engine_pages, fetch_debug_pages, matched_map,
                             network_entries, runtime_map, structured_map)
from core.debug_keys import EXPLORE_PREFIX, is_content_key
from core.paths import ARGS_PARTS, data_path, job_run_dir
from core import quality as Q
from core.urls import RuleCarrier

ROOT = pathlib.Path(__file__).resolve().parent.parent
AGSVC = ROOT / "appservice"
#: 启动器的参数文件。**放在 data/ 下**（运行时数据，AGENTS #1）——它长在 `appservice/`
#: 只是历史约定：`legado-gradle.bat` 会 `pushd` 进 App 仓库，测试 JVM 的 CWD 是别人的
#: 目录，所以这个文件只能靠「挨着启动器」或环境变量定位。现在由我们写出绝对路径，
#: 并用 `LEGADO_APPSERVICE_ARGS` 交给那次 Gradle（见 `_run_launcher`）
ARGS = pathlib.Path(data_path(*ARGS_PARTS))
LAUNCHER = AGSVC / "legado-gradle.bat"
LAUNCHER_CLASS = "io.legado.app.service.DebugServiceLauncher"

#: 正文规则为空时注入的**占位规则**：只为了让 App 去请求并渲染正文页。
#:
#: 上游 `WebBook.getContent` 在 `content` 为空时**直接返回章节地址、一个请求都不发**
#: （`getContentRule().content.isNullOrEmpty()` 那一段），所以规则为空的源连正文页都
#: 拿不到、运行时形状也采不到。注入一条非空规则即可让它走完整链路。
#:
#: **必须选「故意选不中」的规则**：实测 `body@html` 会把整页 HTML 当正文 →
#: `verdict=pass`（假成功，用户以为规则写好了）；`#legado_probe@html` 选不中任何节点 →
#: 引擎报 `ContentEmptyException`，而**材料完全一样**（渲染后 DOM + 运行时形状）。
#: 无论哪种，占位规则的结论都不算数——见 `_mark_placeholder`。
PLACEHOLDER_CONTENT_RULE = "#legado_probe@html"

#: 退出码 → 文案。**与 `DebugService.kt` 的常量一一对应**，改那边要改这里；
#: 契约钉在 `tests/test_jvm_debug_contract.py::test_exit_codes_match_the_service`。
CODE_TEXT = {
    0: "正常",
    2: "零事件（一条都没收到）",
    3: "超时（已收到的是部分结果）",
    4: "入参/输入错误或进程内异常",
    5: "事件流被截断（没等到终止事件）",
}

#: **批量校验与调试共用一把锁**：两条链都写 `appservice/args.properties`（批量校验写
#: keyword/depth，调试写 file/key/out），而那个文件是**另一个进程**的入参入口——
#: 同时跑会互相踩（参数被改写），那种失败看起来像「JVM 坏了」。锁仍然必须有，
#: 理由就是那个参数文件。非阻塞获取——拿不到就直说，**不排队**：排队会让界面上的一张
#: 卡片转十几分钟，那比一句「另一个任务在跑」糟得多。
#:
#: **两侧都必须真拿这把锁**（`run_jvm_debug` 与 `backend/api/jvm.py` 的批量校验）：
#: 只有一侧拿，注释里那句「共用」就成了一个读起来像存在的保护（AGENTS #12）。
RUN_LOCK = threading.Lock()

def _write_debug_manifest(run_dir: pathlib.Path, src: Dict[str, Any], key: str,
                          timeout: int, args_path: pathlib.Path, src_file: str,
                          ndjson_path: pathlib.Path, job_id: str = "") -> None:
    """调试任务也留一份任务信封：这次调试用了哪个源、哪个词、材料写到哪。

    与批量校验 manifest 同一立场：SQLite/返回体是事实源，这个文件是**崩溃后仍可
    逐项对出**的复查交付物。``job_id`` 是运行目录与任务行的关联键——运行目录的
    过期清理由它决定（`backend/jobs/runner.sweep_run_dirs`）。
    """
    envelope = {
        "schema": 1,
        "kind": "jvm_debug",
        "job_id": str(job_id or ""),
        "owner_pid": os.getpid(),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source_url": str(src.get("bookSourceUrl") or ""),
        "key": key,
        "timeout": int(timeout),
        "paths": {"args": str(args_path), "source": str(src_file),
                  "events": str(ndjson_path)},
    }
    try:
        (run_dir / "manifest.json").write_text(
            json.dumps(envelope, ensure_ascii=False, indent=1),
            encoding="utf-8", newline="\n")
    except OSError:
        pass

#: 拿不到 `RUN_LOCK` 时的**同一句话**。批量校验与调试是同一把锁、同一个原因，
#: 两处各写一份就会在界面上长得不一样，而用户看不出那其实是同一件事。
BUSY_REASON = ("另一个本机引擎任务在跑（批量校验与调试共用同一个参数文件），"
               "等它跑完再来")


def _props_escape(value: str) -> str:
    """Java Properties 的转义（读它的是 `AppserviceEnv.loadArgs` → `Properties.load`）。

    反斜杠在 properties 里是**转义符**：规则里的 ``\\d`` 会被读成 ``d``、
    ``\\u4e2d`` 会被读成「中」——透明改名，不是报错（2026-10-20 审出的静默改写）。
    路径/URL 没有反斜杠时这一步是恒等变换。
    """
    out = str(value).replace("\\", "\\\\")
    out = out.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return out


def _write_args(src_file: str, key: str, out_file: str, timeout: int, cookie: str = "",
                proxy: str = "", args_path: Optional[pathlib.Path] = None,
                extra: Optional[List[Tuple[str, str]]] = None) -> None:
    """写 args.properties。

    ``extra``：调用方追加的键值对（如 rule_try 的 ``try_body`` / ``try_step``）——
    **这份文件的格式只有这里一份**，别让调用方在拿到路径后自己再拼一遍。
    **值一律过 :func:`_props_escape`**：自由文本（规则、关键词）走 properties 不转义
    就会被 `Properties.load` 改写。

    **必须 `newline="\\n"`**：这是 git 跟踪的文件，而 `write_text` 在 Windows 上把 `\\n`
    翻成 `\\r\\n`——跑一次就把工作区弄脏（内容与 HEAD 逐字节相同，只差行尾，
    `git diff` 连内容都不显示）。
    """
    pairs: List[Tuple[str, str]] = [
        ("file", pathlib.Path(src_file).as_posix()),
        ("key", key),
        ("out", pathlib.Path(out_file).as_posix()),
        ("timeout", str(timeout)),
    ]
    if cookie:
        pairs.append(("cookie", cookie))
    # 浏览器那一侧的代理（Chrome 只认启动参数；与源 header 里那个 OkHttp 代理配套）。
    # **写进这个文件而不是环境变量**：常驻 daemon 早就起来了、环境变量它读不到；
    # 而这个文件每次运行都重写，`AppserviceEnv.loadArgs()` 现读现用
    if proxy:
        pairs.append(("proxy", proxy))
    pairs.extend((str(name), str(value)) for name, value in (extra or []))
    lines = ["# 由 core/jvm_debug.py 生成（批量校验时后端会重写它）"]
    lines += ["%s=%s" % (name, _props_escape(value)) for name, value in pairs]
    target = args_path or ARGS
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines + [""]), encoding="utf-8", newline="\n")


def _run_launcher(timeout_min: int = 20, args_path: Optional[pathlib.Path] = None,
                  env_snapshot: Optional[Dict[str, str]] = None) -> Tuple[int, float, str, str]:
    """拉一次 Gradle（阻塞）。返回 `(退出码, 墙钟秒, stdout, stderr)`。

    单独一个函数是为了让测试能把它换成假的——**不跑 Gradle 也能测组装逻辑**。

    **env 用提交时冻结的那份**（`env_snapshot`，含 `LEGADO_REPO` 等四件）：排队后用户
    改了设置或 PATH，这次 Gradle 仍按提交时的环境跑；没有冻结就沿用调用方环境。
    """
    t0 = time.time()
    env = {**(env_snapshot or os.environ),
           # 参数文件在哪：**必须显式告诉它**（`AppserviceEnv.loadArgs` 的第 1 候选）。
           # 不给的话它退回「挨着启动器找」——那里现在没有这个文件，而表现是启动器
           # 打印一句「找不到 args.properties，跳过」之后**什么都不跑**
           "LEGADO_APPSERVICE_ARGS": str(args_path or ARGS)}
    p = subprocess.run(
        ["cmd", "/c", str(LAUNCHER), ":app:testAppDebugUnitTest",
         "--tests", LAUNCHER_CLASS, "--rerun"],
        cwd=str(AGSVC), env=env, capture_output=True, text=True, errors="replace",
        timeout=timeout_min * 60)
    return p.returncode, time.time() - t0, (p.stdout or ""), (p.stderr or "")


def _read_ndjson(path: str) -> List[Dict[str, Any]]:
    f = pathlib.Path(path)
    if not f.exists():
        return []
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]


def _env_error(readiness_result: Optional[Dict[str, Any]] = None) -> Tuple[str, Dict[str, str]]:
    """把提交时的 readiness 快照转换成执行前置结果。"""
    from core import jvm_env, settings_store

    if readiness_result is None:
        conf = settings_store.load().get("jvm", {})
        readiness_result = jvm_env.readiness(
            conf.get("app_repo", ""), conf.get("android_sdk_dir", ""))
    st = readiness_result
    if st.get("ok"):
        return "", jvm_env.process_environment(st)
    bad = [c for c in (st.get("checks") or []) if not c.get("ok")]
    first = bad[0] if bad else {}
    hint = first.get("hint") or "在「设置 → JVM 校验」里填 App 源码目录并检查环境"
    return "本机引擎不可用：%s —— %s" % (first.get("name") or "环境就绪检查未通过", hint), {}


def default_launcher(notes: List[str], args_path: Optional[pathlib.Path] = None,
                     env_snapshot: Optional[Dict[str, str]] = None) -> Callable[[], Tuple[int, float, str, str]]:
    """产品默认的拉起方式：**优先常驻 daemon，不可用回落 Gradle**。

    daemon 的 boot 经 Gradle（必先编译，见 `core.jvm_daemon` 的模块注释），所以
    **daemon 进程里跑的永远是当前源码**——原先「dump 比 .kt 旧就不用常驻」那道
    判定随直起一起退场（旧字节码的失败模式结构性消失）。

    `notes` 是**回落的痕迹**：`run_jvm_debug` 会把它接到第一条 step 的附注上——
    静默降级会让「常驻一直没生效」永远没人发现（而用户只会觉得「也没快多少」）。
    """
    from core import jvm_daemon
    target_args = args_path or ARGS
    if env_snapshot is None and target_args == ARGS:
        fallback = _run_launcher
    elif env_snapshot is None:
        fallback = lambda: _run_launcher(args_path=target_args)  # noqa: E731
    else:
        fallback = lambda: _run_launcher(  # noqa: E731
            args_path=target_args, env_snapshot=env_snapshot)
    return jvm_daemon.launcher_from_args(
        on_note=notes.append, fallback=fallback,
        args_file=str(target_args))


def verify_generated(source: Dict[str, Any], keyword: str, detail_url: str = "",
                     timeout: int = 60, out_path: str = "") -> Dict[str, Any]:
    """**生成之后的验证**：跑一次本机引擎（十-5）。生成链与 Web 那条路**共用这一份**。

    为什么收在这里而不是各写一份：两条路（CLI 的 `services.add_source.run_add`、Web 的
    `backend/api/ops.py`）验的是同一件事——「这份刚生成的源在 App 的真引擎上跑得通吗」。
    各写一份就会漂，而漂的表现是**两边的结论不一样**，看的人不知道该信哪个。
    离线推断（静态材料上的候选与样本比对）看到的是**另一份东西**：它跑不了 JS、
    没有登录态，对 L2–L4 的页面注定不同——那份结论只用于挑选，不是「通过」。

    两条边界：

    - **引擎不可用不推翻生成结果**：没配 App 源码目录 / 另一个本机引擎任务在跑 / 零事件时，
      源照样生成，只把「这次没验成 + 为什么」带回去（AGENTS #4：原因要走到用户眼前）。
      生成的验证是**附加证据**，不是生成的必要条件。
    - **证据原文要剥掉**（`strip_evidence`）：Web 那条路的结果会写进 jobs 表并走 SSE，
      整页 HTML + 逐段原文会撑爆它；判定结论（verdict / detail / all_ok）完整保留。
      CLI 只打印，剥掉也无损——**一份行为，两处都安全**。

    调试目标：有搜索规则用关键词（搜索 → 详情 → 目录 → 正文整条链）；没有搜索规则的源
    （「仅发现」模式生成的）拿详情页当入口。**App 固定取第一条候选**，没有 pick 这个口。
    """
    from core.paths import data_path
    from core.verify import strip_evidence

    from core import settings_store

    src = dict(source or {})
    from core.proxy_policy import proxy_for_source

    proxy = proxy_for_source(src)      # 按源判据（`core.proxy_policy`），不是「配了就全走」
    key = (keyword if str(src.get("searchUrl") or "").strip()
           else (detail_url or str(src.get("bookSourceUrl") or "")))
    out = run_jvm_debug(src, key=key, timeout=timeout, proxy=proxy,
                        out_path=out_path or data_path("app_probe",
                                                       "quick_add_verify.ndjson"))
    if out.get("error") and not out.get("steps"):
        return {"steps": [], "pages": [], "all_ok": None, "skipped": True,
                "engine": "jvm", "source": "jvm", "error": out["error"]}
    # 事件流对「生成预览」没用，且它是这里最占体积的一块（判定要看的是 steps）
    out.pop("events", None)
    return strip_evidence(out)


def _header_map(source: Dict[str, Any]):
    """把源的 ``header`` 变成 dict——**App 认的就是这个形态**。

    `BaseSource.getHeaderMap()` 是 ``GSONStrict.fromJsonObject<Map<String,String>>(header)``：
    **JSON**。所以行式串（``User-Agent: x``）在 App 里解不出来、整块被跳过——实测库里 32 条
    行式历史的 UA 就没生效过，而我们自己生成的源也是行式（一起改，见 `core/build.py`）。

    三种返回：dict（能合并）、``None``（`@js:` / `<js>`——**脚本形态，别动它**：合并会改变它
    的语义，只能放弃注入并让调用方知道）、``{}``（空）。
    """
    raw = (source or {}).get("header")
    if not raw:
        return {}
    # 解析只有一处（`core.fetch.parse_source_header`）：JSON/换行/BOM/JS 的边界都在那。
    # 这里只多一个「脚本形态」判定——脚本合并不了，必须让调用方知道。
    from core.fetch import header_is_script, parse_source_header

    if header_is_script(raw):
        return None
    head, _why = parse_source_header(raw)
    return head


def webview_unsupported(value: Any) -> List[Dict[str, str]]:
    """保留 App 实际撞上的 WebView 能力边界；**逐条**校验，形状不对的丢弃并打日志。

    「丢弃」在这里等于把一条原因从用户眼前拿掉（AGENTS #4），所以不许静默：条数进日志。
    整块不是 list 只有一种正常情形——侧车没这个键（`None`），其余都值得留痕。
    """
    if not isinstance(value, list):
        if value is not None:
            print("警告：侧车 webview_unsupported 不是列表（%s），整块丢弃"
                  % type(value).__name__, flush=True)
        return []
    out: List[Dict[str, str]] = []
    dropped = 0
    for item in value:
        if not isinstance(item, dict):
            dropped += 1
            continue
        code = item.get("code")
        url = item.get("url")
        phase = item.get("phase")
        if not isinstance(code, str) or not code.strip():
            dropped += 1
            continue
        if not isinstance(url, str) or phase not in ("debug", "matched"):
            dropped += 1
            continue
        out.append({"code": code, "url": url, "phase": phase})
    if dropped:
        print("警告：侧车 webview_unsupported 有 %d 条形状不对，已丢弃（保留 %d 条）"
              % (dropped, len(out)), flush=True)
    return out


def applied_proxy(source: Dict[str, Any]) -> str:
    """源 header 里**实际会生效的代理**（App 读 `proxy` 键，见 `apply_proxy_header`）。

    「这次到底走没走代理」的唯一判据：App 的 `getHeaderMap()` 只认 JSON，行式/脚本
    header 读不出 → 空串。不要在别处用 ``"proxy" in header`` 猜——脚本文本或普通头的
    值都会误中。
    """
    from core.fetch import header_text

    if not header_text((source or {}).get("header")).startswith("{"):
        return ""
    head = _header_map(source)
    return str((head or {}).get("proxy") or "").strip()


def apply_proxy_header(source: Dict[str, Any], proxy: str) -> Dict[str, Any]:
    """把代理写进**源的 header**（JSON），返回副本（不改调用方那份）。

    **为什么是 header**：上游 `AnalyzeUrl` 的 init 从 `source.getHeaderMap()` 取 ``proxy`` 键，
    取到就当这次请求的 OkHttp 代理（并从 header 里去掉，见 `AnalyzeUrl.kt` 的 init）——
    这是 App 唯一认的注入点，所以不用改 Kotlin。

    空代理 = 直连：**一个字都不动**（不写一个空值的 proxy 键——看起来像生效中的设置）。
    header 是 `@js:` / `<js>` 脚本时同样不动：那是脚本，我们合并不了（这一次就没有代理可用，
    调用方要知道——见返回体本身的形状）。
    """
    src = dict(source or {})
    proxy = str(proxy or "").strip()
    if not proxy:
        return src
    head = _header_map(src)
    if head is None:                       # @js / <js>：脚本形态，不碰
        return src
    head["proxy"] = proxy
    src["header"] = json.dumps(head, ensure_ascii=False)
    return src


def page_from_engine(url: str, *, timeout: int = 60, render: bool = True,
                     with_requests: bool = False):
    """**让引擎去取这一页，把 App 手上那份 HTML 交回来**（十-5 的编排用）。

    临时源是**一次性的**：`发现::<url>` 让 App 走「发现」分支去取这个地址，源里不需要任何
    规则——我们的目的只是那一页的 body（侧车里的 `engine_html`）。**不落库、不推送、
    不写 App 的任何数据**（与调试那条链同一条纪律）。

    **`render=True` 才是这条口的价值**：光按 URL 抓回来的还是同一份原文（我们的 fetch 就能
    做到），而 L2/L3/L4 要的是**渲染后**的页面——所以给这个地址挂上 App 自己的
    `,{"webView":true}` 选项，让它走 `BackstageWebView`（本机就是 A2 那条浏览器桥：
    真浏览器渲染 + 求值 `js` 选项），交回来的是页面脚本跑过之后的那份 DOM。

    **拿不到就抛，带原因**：调用方据此「这一段规则先不给」，**不退回我们抓的那份**——
    材料不对产出的规则是假成功。
    """
    from core.paths import data_path
    parts = urllib.parse.urlsplit(url)
    origin = "%s://%s" % (parts.scheme, parts.netloc) if parts.netloc else url
    probe = {"bookSourceName": "取页探针", "bookSourceUrl": origin,
             "bookSourceType": 0, "exploreUrl": url}
    # 选项挂在**key 的 URL** 上：App 拿它当 mUrl 交给 AnalyzeUrl，那里才认 `,{...}`
    key_url = url
    if render:
        from core.urls import ensure_option

        after, _state, why = ensure_option(url, "webView", True)
        if why:
            raise RuntimeError("这一页的地址带了解不出的选项，没法挂 webView：%s" % why)
        key_url = after
    key = EXPLORE_PREFIX + key_url
    from core.proxy_policy import proxy_for_source

    out = run_jvm_debug(probe, key=key, timeout=timeout, proxy=proxy_for_source(probe),
                        out_path=data_path("app_probe", "engine_page.ndjson"))
    pages = [p for p in (out.get("pages") or []) if p.get("origin") == "engine"]
    hit = next((p for p in pages if str(p.get("url") or "") == url), None) or (pages[0] if pages else None)
    if not hit:
        raise RuntimeError(out.get("error") or
                           ("引擎这次没把这一页交回来（%s）"
                            % (out.get("code_text") or "未见输出")))
    html = str(hit.get("html") or "")
    if with_requests:
        # L4 的材料：请求本身 +「为什么没留下」的计数（L4 说明见 `core/net_hunt`）。
        return html, list(out.get("network") or []), {
            "events": int(out.get("network_events") or 0),
            "types": str(out.get("network_types") or ""),
            "drops": str(out.get("network_drops") or ""),
        }
    return html


#: 材料种类：引擎交回来的「整页」到底是什么。**判据只有这一份**（后端判、消费方读）。
#:
#: 实测（2026-10-21，同一条源同一页、都声明 webView）：
#:   - 不写 `webJs` → 218461 字节、2071 行、含 `<html>/<div>/<img>` = **渲染后的 DOM**；
#:   - 写 `webJs`   → 27150 字节、137 行 URL、无标签 = **那段脚本的返回值**。
#: 上游 `BackstageWebView(javaScript = webJs ?: jsStr)` 的响应体就是脚本返回值，所以
#: 有 webJs 时 DOM 不再回来。把两者都当「整页」用，就会拿 URL 列表去解 HTML。
MATERIAL_WEBJS_OUTPUT = "webjs_output"
MATERIAL_RENDERED_DOM = "rendered_dom"
MATERIAL_STATIC = "static_html"
#: 读不到渲染事实（老侧车 / 多页渲染里没有事实的那几页）。
#: **读不到 ≠ 静态页**（AGENTS #12）：没有「这次没渲染」这条事实，就不许说它是静态页。
MATERIAL_UNKNOWN = "unknown"
#: **我们自己另抓的一份**（`page.origin == "fetch"`）：走的是普通 HTTP，浏览器压根没参与，
#: 所以它一定是没跑过页面脚本的静态 HTML——这不是「读不到」，是知道。
#: 判据用它把「`@js:` 读 result」的规则拦掉（那种材料里没有 result，拿到的会是整页 HTML）。
MATERIAL_FETCHED = "fetched_html"
#: 整页就是一份 JSON（接口站：`searchUrl` 指向 `/api/search?...`，响应体直接是数据）。
#: 判据是**内容本身能不能整页解析**（`_looks_like_json`），不是看 `Content-Type`——
#: 侧车没带那个头，而「解析得动」正是我们唯一真正需要的事实（AGENTS #12：读不到就不猜）。
MATERIAL_JSON = "json_body"


def _looks_like_json(text: str) -> bool:
    """整页是不是一份 JSON（首字符 `{` / `[` 且能整页解析）。

    要**整页**解析成功，不是「里面有 `{`」：HTML 页里常嵌着 JSON（`<script>var d={...}`），
    按「出现 `{`」判会把普通网页说成接口响应，然后拿 JSON 大纲去喂一份 DOM。
    """
    import json as _json

    t = str(text or "").strip()
    if not t or t[:1] not in ("{", "["):
        return False
    try:
        _json.loads(t)
    except (ValueError, TypeError):
        return False
    return True


def material_kind(page: Any) -> str:
    """这一页的材料种类（纯函数，只读**页上**的事实）。

    判据只看两件事：这次渲染成没成（`page.rendered`，由 `_annotate_render` 判到页上）、
    渲染回来的响应体是不是脚本求值结果（`page.render_js`，侧车 `shadow_last_js_len`——
    上游 `BackstageWebView` 有 `javaScript` 时响应体就是脚本返回值）。
    两者都没有时看 `page.origin`：**我们另抓的**（`fetch`）一定是静态页（浏览器没参与），
    其余（引擎交回的、来源未知）只能说 `unknown`。

    **JSON 先判**：接口站的响应体渲染与否都还是那份 JSON，按 DOM 那条链往下走会把
    它当 HTML 喂大纲（`.html` 里只有一个 `<pre>`）。所以先看内容能不能整页解析。

    **不读源配置**：源里配了 `webJs` 但 URL 没开 `webView` 时那段脚本压根不生效、材料仍是
    真 DOM，按源判会把 DOM 说成脚本输出（AGENTS #12）。
    """
    page = page if isinstance(page, dict) else {}
    if _looks_like_json(str(page.get("html") or "")):
        return MATERIAL_JSON
    rendered = page.get("rendered")
    if rendered is False:
        return MATERIAL_STATIC
    if rendered is not True:
        return (MATERIAL_FETCHED if str(page.get("origin") or "") == "fetch"
                else MATERIAL_UNKNOWN)
    js = page.get("render_js")
    if js is None:
        return MATERIAL_UNKNOWN
    return MATERIAL_WEBJS_OUTPUT if js else MATERIAL_RENDERED_DOM


def _reject_full_page_content(steps: Any, pages: Any) -> None:
    """正文步「取到整页」时改判：**pass 不许留在那里**。

    判据在 `core.debug_steps.looks_like_full_page`（材料自己的页头文字出现在正文里）。
    放在这里而不是 `build_steps` 里，因为**材料是这一步之后才补上的**——判据要拿
    同一份材料当锚。实测（2026-10-23 发发漫画）：`body@html` 取到 2534 字符、
    含「大家都在搜/首页/排行/分类」，引擎照样打「正文页解析完成」。
    """
    from core.debug_steps import (FULL_PAGE_CONTENT_REASON, content_output,
                                 looks_like_full_page)

    by_id = page_map({"pages": pages})
    for step in (steps or []):
        if not isinstance(step, dict) or step.get("name") != "content":
            continue
        if step.get("verdict") != "pass":
            continue
        material = str((by_id.get(str(step.get("page_id") or "")) or {}).get("html") or "")
        if not material:
            continue                      # 没有材料当锚就不判（读不到 ≠ 规则坏了）
        if looks_like_full_page(content_output(step.get("values") or []), material):
            step["verdict"] = "fail"
            step["reason"] = FULL_PAGE_CONTENT_REASON
            step["detail"] = FULL_PAGE_CONTENT_REASON


def _annotate_render(pages: Any, out: Dict[str, Any]) -> None:
    """把「这一页走没走渲染」判到**页**上（前端只读事实，不再自己比地址）。

    为什么必须在这里判、而不是让前端比字符串：页面地址身上带着 App 才懂的请求选项
    （`…/1.html,{"webView":true}`），而引擎报回来的渲染地址是**裸地址**——直接比会
    判成「没渲染」，也就是说反（2026-10-21 实测：C 用例渲染成功却会被说成没渲染）。
    剥选项只有一份权威实现（`core.urls.RuleCarrier.parse(..., strict=False)`，AGENTS #20），前端没有、也
    不该有第二份。

    落什么：
      - 命中页写 `rendered`：这一页就是那次渲染的结果（成功与否）；
      - 失败时写 `render_reason`——原因不写，用户只剩「失败了」三个字（AGENTS #4）；
      - 渲染成功且有 `render_js` 事实时写 `render_js`（响应体是不是脚本求值结果）；
      - 渲染成功且有 `settled` 事实时写 `render_settled` / `settle_reason` /
        `settle_idle_ms`（页面安静判据；未稳定也要能走到 plan）；
      - **每一页**都写 `material_kind`（`material_kind()` 一份判据，含 unknown）——
        没有渲染事实的页也写，消费方据此知道「读不到」，不必自己再猜。
    侧车没有渲染键（老侧车）时只跳过渲染事实部分：**读不到 ≠ 没渲染**（AGENTS #12）。
    """
    if out.get("rendered") is not None:
        render_url = str(out.get("render_url") or "")
        rendered = int(out.get("rendered") or 0)
        reason = str(out.get("render_reason") or "")
        # `shadow_rendered` 是**成功计数**，而 `shadow_last_url` 是**最后一次调用的地址**
        # （含失败那次）：前一次渲染成功、最后一次失败时，`rendered>0` 会把失败页标成已渲染。
        # 扣掉 `render_reason` 才是这一页的事实。
        ok = bool(rendered) and not reason
        render_js = out.get("render_js")
        settled_fact = out.get("settled")
        settle_reason = str(out.get("settle_reason") or "")
        settle_idle = out.get("settle_idle_ms")
        bare_render = RuleCarrier.parse(render_url, strict=False).selector.rstrip("/") if render_url else ""
        for page in pages or []:
            if not isinstance(page, dict):
                continue
            bare = RuleCarrier.parse(str(page.get("url") or ""), strict=False).selector.rstrip("/")
            if bare_render and bare == bare_render:
                page["rendered"] = ok
                if reason:
                    page["render_reason"] = reason
                if ok and render_js is not None:
                    page["render_js"] = bool(render_js)
                if ok and isinstance(settled_fact, bool):
                    page["render_settled"] = settled_fact
                    if settle_reason:
                        page["settle_reason"] = settle_reason
                    if isinstance(settle_idle, int) and not isinstance(settle_idle, bool):
                        page["settle_idle_ms"] = settle_idle
    for page in pages or []:
        if isinstance(page, dict):
            page["material_kind"] = material_kind(page)


def _mark_placeholder(steps: Any) -> None:
    """正文步用的是**占位规则**取材料：结论改写成「未验证」，别让引擎的判定冒充验证。

    为什么不留引擎原判：占位规则（`PLACEHOLDER_CONTENT_RULE`）不是源里的规则，跑出来的
    `fail`（`ContentEmptyException`）会被读成「这个源正文坏了」——而我们根本没用它的规则。
    `unknown` + 一句原因才是事实（AGENTS #4：原因要走到用户眼前）。
    """
    for step in steps or []:
        if isinstance(step, dict) and step.get("name") == "content":
            step["verdict"] = Q.VERDICT_UNKNOWN
            step["ok"] = False
            step["probe_only"] = True
            step["detail"] = ""


def run_jvm_debug(source: Dict[str, Any],
                  key: str = "我",
                  timeout: int = 60,
                  cookie: str = "",
                  proxy: str = "",
                  out_path: str = "",
                  run_dir: Optional[pathlib.Path] = None,
                  keep_run_dir: bool = False,
                  job_id: str = "",
                  launcher: Optional[Callable[[], Tuple[int, float, str, str]]] = None,
                  readiness_result: Optional[Dict[str, Any]] = None,
                   ) -> Dict[str, Any]:
    """跑一次 JVM 调试，返回结果体。

    ``out_path`` 只是给测试用的覆盖口；未指定时会在 `data/app_probe/runs/` 下创建
    本次调试的独立目录（``run_dir`` 指定就用它——任务链按任务号定目录，见
    ``backend/jobs/jvm_debug_job``），``keep_run_dir`` 说不清场：任务链要把
    ``debug.ndjson`` 与事件账本留着给时间线看，**不删**（删的是 CLI 那条一次性用法）。

    ``launcher`` 是**「拉起那一步」的替换口**（签名同 :func:`_run_launcher`）：
    不给就用 :func:`default_launcher`——**优先常驻 daemon、不可用回落 Gradle**（D2）。
    直起（`java @argfile`）与常驻都从这条缝接进来。
    **参数拼装 / NDJSON 与侧车解析 / 结果组装只有这一份**——三条拉起方式各写一份，
    就会出现「命令行跑出来的和界面上跑出来的不一样」（这就是本模块存在的理由）。
    """
    out: Dict[str, Any] = {
        "source": "jvm",
        "steps": [],
        "pages": [],
        "all_ok": True,
        "events": [],
        "error": "",
    }
    # 代理走**源的 header**（App 唯一认的注入点）：只影响交给 App 的那份，
    # 调用方手里那份不动；`proxy` 同时用于我们自己的补抓（fetch_debug_pages）
    src = apply_proxy_header(source or {}, proxy)
    # 正文规则为空 → App 直接短路（不发请求、不渲染、采不到运行时形状）。注入一条
    # 「故意选不中」的占位规则只为了把页面材料取回来；它的结论不算数（`_mark_placeholder`）。
    # **只在正文步注入**：别的段（搜索/详情/目录）各有自己的规则族，不欠这一条。
    placeholder = ""
    if is_content_key(key) and not str((src.get("ruleContent") or {}).get("content") or "").strip():
        rule_content = dict(src.get("ruleContent") or {})
        rule_content["content"] = PLACEHOLDER_CONTENT_RULE
        # `apply_proxy_header` 是浅拷贝：嵌套的 ruleContent 与调用方共享，必须换新 dict
        src = dict(src, ruleContent=rule_content)
        placeholder = PLACEHOLDER_CONTENT_RULE
    if not str(src.get("bookSourceUrl", "") or "").strip():
        out["error"] = "缺少 bookSourceUrl（它同时是 cookie 注入的键，不能空）"
        return out
    # Web 调试由路由在提交时生成 readiness；CLI/旧调用没有快照时才现场探测。
    # 这样排队后不会因为用户改了设置或 PATH 而换一套 JVM。
    # **回放不过这一关**：它不拉起引擎，`launcher` 自己就是「引擎已跑完」的替身，
    # 拿 App 源码目录 / SDK 去拦它只会把「本机能看界面」这件事拦掉。
    preflight = ((None, dict(os.environ)) if launcher
                 else (_env_error(readiness_result) if readiness_result is not None
                       else _env_error()))
    if isinstance(preflight, tuple):
        env_err, env_snapshot = preflight
    else:  # 测试/CLI 覆盖旧的提示钩子时仍可直接替换
        env_err, env_snapshot = str(preflight or ""), dict(os.environ)
    if env_err:
        out["error"] = env_err
        return out

    if not RUN_LOCK.acquire(blocking=False):
        out["error"] = BUSY_REASON
        return out
    # Web 请求不再共用固定的输出/参数文件；测试或 CLI 显式给 `out_path` 时仍保留
    # 原来的覆盖口。每个真实请求有自己的目录，daemon 收到的路径也随请求走。
    owns_run_dir = not bool(out_path)
    if owns_run_dir:
        run_dir = pathlib.Path(run_dir) if run_dir else (
            job_run_dir("debug", uuid4().hex, data_path()))
        run_dir.mkdir(parents=True, exist_ok=True)
        ndjson_path = run_dir / "debug.ndjson"
        args_path = run_dir / "args.properties"
        saved = ""
    else:
        ndjson_path = pathlib.Path(str(out_path))
        args_path = ARGS
        saved = ARGS.read_text(encoding="utf-8") if ARGS.exists() else ""
    ndjson = str(ndjson_path)
    src_file = str((run_dir if owns_run_dir else ndjson_path.parent) / "source.json")
    meta_file = pathlib.Path(str(ndjson) + ".meta.json")
    code = -1
    cost = 0.0
    #: 拉起方式留下的痕迹（常驻不可用 → 回落了）。**必须露出来**：静默降级会让
    #: 「常驻一直没生效」永远没人发现，而用户只会觉得「也没快多少」。
    launch_notes: List[str] = []
    try:
        for p in (pathlib.Path(ndjson), meta_file):
            if p.exists():
                p.unlink()
        # **绝对路径**：这两个路径写给**另一个进程**（启动器会 pushd 到 App 仓库根），
        # 相对路径会落到那里去（后端的 `_export_sources_file` 也是同一条纪律）
        pathlib.Path(src_file).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(src_file).write_text(json.dumps([src], ensure_ascii=False),
                                          encoding="utf-8", newline="\n")
        _write_args(src_file, key, ndjson, timeout, cookie, proxy, args_path=args_path)
        if owns_run_dir:
            _write_debug_manifest(run_dir, src, key, timeout,
                                  args_path, src_file, ndjson_path, job_id=job_id)
        if launcher:
            launch = launcher
        elif owns_run_dir:
            launch = default_launcher(launch_notes, args_path=args_path,
                                      env_snapshot=env_snapshot)
        else:
            launch = default_launcher(launch_notes, env_snapshot=env_snapshot)
        _, cost, _so, _se = launch()
    except Exception:
        # 崩溃现场保留：manifest/半成品材料是「这次为什么炸」的唯一证据。
        # 过期清理由 `backend/jobs/runner.sweep_run_dirs` 按**任务行**兜底
        # （目录寿命跟着行走，不在这儿按个数删）。
        raise
    finally:
        # 还原：批量校验与调试共用这一个参数文件，别把调试的参数留在里面
        if saved:
            ARGS.write_text(saved, encoding="utf-8", newline="")
        RUN_LOCK.release()

    events_raw = _read_ndjson(ndjson)
    meta: Dict[str, Any] = {}
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    code = int(meta.get("code", -1))
    out["code"] = code
    out["code_text"] = CODE_TEXT.get(code, "未知（没产出侧车）")
    out["cost_sec"] = round(cost, 1)
    out["cookie_len"] = int(meta.get("cookie_len") or 0)
    # 「没带登录态」要说得出为什么：sidecar 一直有 `cookie_note`（`no_cookie_for_domain` /
    # `store_error: …`），只带 len 的话界面只能说「没带」——本机与真机的第一差异就没法归因
    out["cookie_note"] = str(meta.get("cookie_note") or "")
    # WebView 能力边界是运行级证据，不参与步骤判定；类型不对时显式降级为空。
    out["webview_unsupported"] = webview_unsupported(
        meta.get("webview_unsupported")
    )
    # 渲染事实（S3-4）：**这次有没有真的走浏览器渲染**，以及没走的原因。
    # 为什么必须单独带出来：`pages[].origin == "engine"` 只说明那份 HTML 是引擎取回来的，
    # 不等于「渲染过」——实测源没在 URL 上声明 webView 时它同样是静态页
    # （`rendered=0`、48KB），加 `{"webView":true}` 后才是渲染页（`rendered=1`、218KB）。
    # 少了这一项，界面只能靠 origin 猜，而猜错的方向正好是「以为拿到了真页面」。
    #
    # **读不到 ≠ 没渲染**（AGENTS #12）：老侧车没有这些键时给 None，不许补 0——那会把
    # 「这份侧车没说」写成「这次没渲染」，一个凭空多出来的结论。
    has_shadow = "shadow_rendered" in meta
    out["rendered"] = int(meta.get("shadow_rendered") or 0) if has_shadow else None
    out["webview_calls"] = (int(meta.get("shadow_webview_calls") or 0)
                            if "shadow_webview_calls" in meta else None)
    #: 被渲染的那一页地址（空=没渲染过）。前端据此判断「渲染的是不是我看的这一页」
    out["render_url"] = str(meta.get("shadow_last_url") or "") if has_shadow else ""
    #: 没渲染成的原因（`no_url` / `browser_unavailable` / `unsupported_is_rule*` /
    #: 渲染失败原因；空串 = 渲染成功或没走到）
    out["render_reason"] = str(meta.get("shadow_last_reason") or "") if has_shadow else ""
    #: 这次渲染的响应体是不是脚本求值结果（`shadow_last_js_len > 0`）。老侧车没有这个键 →
    #: None：「读不到传没传 JS」不是「没传 JS」（AGENTS #12）。
    out["render_js"] = (int(meta.get("shadow_last_js_len") or 0) > 0
                        if "shadow_last_js_len" in meta else None)
    #: 页面**安静下来没**（侧车用 MutationObserver + readyState + 资源计数判的）。
    #: False = 交回的材料是填充中的快照。老侧车没有这个键 → None
    #: （「读不到」不许写成「没稳定」，AGENTS #12）。
    out["settled"] = (bool(meta.get("shadow_last_settled"))
                      if "shadow_last_settled" in meta else None)
    #: 等待期采样了几次（诊断）。
    out["settle_samples"] = (int(meta.get("shadow_settle_samples") or 0)
                             if "shadow_settle_samples" in meta else None)
    #: 未安静时最后一次变化的类目（mutation / resource / loading / state_error）与
    #: 已静止时长（毫秒）；安静时 reason 为 quiet。缺键不是结论。
    out["settle_reason"] = (str(meta.get("shadow_last_settle_reason") or "")
                            if "shadow_last_settle_reason" in meta else "")
    out["settle_idle_ms"] = (int(meta.get("shadow_settle_idle_ms") or 0)
                             if "shadow_settle_idle_ms" in meta else None)
    out["hint"] = str(meta.get("hint") or "")
    # 源级的**静态错配**（与这次抓取结果无关，读 Legado 源码才知道的那些）。
    # 判据一份在 `core.quality.static_misconfig_notes`——这里只是把它**接到用户眼前**：
    # 那条判据早就写好、有测试，却一直没有生产消费者（AGENTS #4：原因产生了没人看，
    # 等于没有）。典型一条：「配了 webJs 但 URL 规则没开 webView → 这段 JS 不会生效」。
    # **它是运行事实，不是下一步动作**：动作仍由 `core/agent_plan` 一处判。
    try:
        from core.quality import static_misconfig_notes

        notes = static_misconfig_notes(src)
        if notes:
            out["static_notes"] = list(notes)
    except Exception as exc:  # 静态检查绝不能带走一次调试的结果
        print("[jvm_debug] 静态错配检查失败：%s: %s" % (type(exc).__name__, exc))
    # L4 诊断：network 是过滤后的可用材料，下面三项说明「浏览器发过什么」以及
    # 「为什么材料没有留下」。只进排障，不参与调试结论。
    out["network_events"] = int(meta.get("network_events") or 0)
    out["network_types"] = str(meta.get("network_types") or "")
    out["network_drops"] = str(meta.get("network_drops") or "")
    # 事件：`[{"t": 秒, "text": 原文}]`（抽屉按这个渲染）
    out["events"] = [{"t": round((e.get("elapsed_ms") or 0) / 1000.0, 3),
                      "text": e.get("text", "")} for e in events_raw]
    if not events_raw:
        # 侧车错误比“零事件”更具体：旧启动器即使仍写 code=2，
        # 只要留下 error 就不能把进程内异常洗成通用的零事件诊断。
        sidecar_error = str(meta.get("error") or "").strip()
        if sidecar_error:
            out["error"] = "本机引擎异常：" + sidecar_error
        elif code == 4:
            out["error"] = "本机引擎入参/输入错误：见侧车"
        else:
            out["error"] = "本机引擎一条事件都没收到。" + out["hint"]
        out["network"] = network_entries(meta.get("network"))
        if owns_run_dir and not keep_run_dir:
            shutil.rmtree(str(run_dir), ignore_errors=True)
        return out

    # 第三期 matched_html 回填：本机引擎会把每段规则命中的 DOM 带回来，
    # 形状 {url: {step: html}}——**过一道显式闸门**（AGENTS #22），不合法就整块忽略并留日志。
    # structured 的失败原因由 build_steps 并进对应段的 notes（AGENTS #4），这里不用接。
    # runtime（L3 运行时形状）同样过闸门，build_steps 把它挂在正文步上。
    steps = build_steps(events_raw, matched=matched_map(meta.get("matched_html")),
                        structured=structured_map(meta.get("structured")),
                        runtime=runtime_map(meta.get("runtime")))
    if placeholder:
        # 材料来自占位规则这件事必须留在结果里：消费方（界面 / 后续判据）据此知道
        # 「这次正文没验证」。只放页面上不够——它是**这次运行**的属性。
        out["placeholder_rule"] = placeholder
        _mark_placeholder(steps)
    # 拉起方式的痕迹进附注（回落了要说出来；正常走常驻时这里是空的）。
    # 放最后一段附注**之前**：先讲「这次是怎么跑起来的」，再讲「跑的过程中缺了什么」
    if launch_notes and steps:
        steps[0]["notes"] = list(steps[0]["notes"]) + launch_notes
        steps[0]["has_notes"] = True
    try:
        # 引擎取回来的整页（侧车里的 `engine_html`，见 DebugService.EngineHtmlCollector）：
        # 有它就用它——**那是 App 手上的那份**，比我们另抓一遍真，而且不用再发请求
        out["pages"] = fetch_debug_pages(steps, src, proxy=proxy,
                                         engine_html=engine_pages(meta.get("engine_html")))
        _annotate_render(out["pages"], out)
        # 渲染事实已定，再写每页「这份材料能回答什么」——构建时算会把渲染后的页判成 needs_render。
        from core.page_layer import annotate_material_verdict

        annotate_material_verdict(out["pages"])
        _reject_full_page_content(steps, out["pages"])
    except Exception as e:
        # 补证据失败绝不能把已经拿到的判定丢掉
        if steps:
            steps[0]["notes"] = list(steps[0]["notes"]) + ["页面抓取整体失败：%s" % e]
            steps[0]["has_notes"] = True
    # 抓包（侧车 `network` 键）：L4 的材料。形状闸门在 `core.debug_steps.network_entries`，
    # 它与 `pages[]` 一样是**证据**——坏了整块丢掉，但绝不带走已经拿到的判定
    out["network"] = network_entries(meta.get("network"))
    out["steps"] = steps
    out["all_ok"] = all(s["ok"] for s in steps)
    # 详情组一键填充建议内嵌进结果（材料与锚点都是这次调试现成的；
    # 建议失败不带走判定——纪律见 core.autofill.attach_autofill）
    from core.autofill import attach_autofill
    attach_autofill(steps, out.get("pages") or [])
    sidecar_error = str(meta.get("error") or "").strip()
    if sidecar_error:
        out["error"] = "本机引擎异常：" + sidecar_error
    elif code == 2:
        out["error"] = "本机引擎一条事件都没收到。" + out["hint"]
    elif code == 4:
        out["error"] = "本机引擎入参/输入错误：见侧车"
    elif code in (3, 5) and steps:
        # 超时/截断：**保留部分结果**，把状态写进第一条 step 的附注（同「补抓失败」
        # 那一手：结论比诊断重要）。`all_ok` 不因此变 False——它只说「有没有 fail」
        if steps:
            steps[0]["notes"] = list(steps[0]["notes"]) + [
                "本机调试：%s" % out["code_text"]]
            steps[0]["has_notes"] = True
    # 清场：CLI/一次性调用不留现场（ndjson 已在返回体里投影过）；任务链
    # （keep_run_dir=True）留着——时间线读的就是运行目录里的账本
    if owns_run_dir and not keep_run_dir:
        shutil.rmtree(str(run_dir), ignore_errors=True)
    return out
