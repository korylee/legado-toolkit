# -*- coding: utf-8 -*-
"""JVM 批量校验的执行引擎（自 backend/api/jvm.py 原样搬出）。

manifest 写盘、参数文件、Gradle/daemon 调用、结果读回与落库都在这里，经
`runner.register("jvm_run")` 注册进 JVM lane；backend/api/jvm.py 只留 HTTP 编排。
**测试的 patch 面在这个模块**（_run_gradle / _write_meta / _AGSVC / data_dir /
Store / subprocess）——改函数名或搬动前，先扫 tests/test_jvm_run_*.py 与
tests/test_proxy.py 的 patch.object / 源码文本钉子。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool

from backend.api.check_summary import (ITEMS_LIMIT, check_items_from_checks,
                                       summarize_transitions)
from backend.jobs import run_events, runner
from backend.jobs.run_events import append_state as _append_state
from core import settings_store
from core.jvm_debug import RUN_LOCK, applied_proxy
from core.jvm_env import process_environment
from core.loader import _normalize_url
from core.paths import ARGS_PARTS, data_dir, runs_dir
from core.store import Store
_ROOT = Path(__file__).resolve().parents[2]
_AGSVC = _ROOT / "appservice"

def _launcher() -> Path:
    p = _AGSVC / "legado-gradle.bat"
    if not p.exists():
        raise HTTPException(500, "找不到启动器 appservice/legado-gradle.bat")
    return p


def _args_file() -> Path:
    """启动器的参数文件（data/ 下，零件见 `core.paths.ARGS_PARTS`）。

    **在调用时算**：测试会换 `data_dir`，import 时算死的常量会把它钉在真目录上。
    """
    return Path(data_dir()).joinpath(*ARGS_PARTS)


def _runs_root() -> Path:
    """运行目录的根。**调用时算**：测试会换 `data_dir`（同 `_args_file` 的理由）。"""
    return runs_dir(data_dir())


def _cleanup_run_dir(run_dir: Optional[Path]) -> None:
    """整目录删除：只碰本模块创建的运行目录，缺失目录时绝不把当前目录当目标。

    用在**跑之前就早退**的路径上（那时没有任何事件可留）。
    """
    run_events.remove_run_dir(run_dir, _runs_root())


def _trim_run_dir(run_dir: Optional[Path]) -> None:
    """成功清场：只留事件与失败两本账（口径与理由见 ``backend/jobs/run_events``）。

    比整目录删除多留一个事实：这批是怎么跑的、哪几块失败——上一版清掉之后，
    跑成功的批在界面上就只剩 ``result_json`` 里 500 条尾巴。
    """
    run_events.trim_run_dir(run_dir, _runs_root())


def _build_jvm_manifest(*, run_dir: Path, source_file: Path, args_file: Path,
                        out_path: Path, single: bool,
                        runtime: Dict[str, Any],
                        readiness: Dict[str, Any],
                        readiness_fingerprint: str,
                        readiness_checked_at: str, source_count: int,
                        urls: List[str], params: Dict[str, Any],
                        chunks: Optional[List[int]] = None) -> Dict[str, Any]:
    """生成一次提交即固定的 JVM 任务输入快照。

    ``payload`` 会落库，但 worker 仍不应依赖多处散落字段重新推导路径和执行计划。
    manifest 的哈希只覆盖实际字段；worker 读到后先验哈希，再消费这份快照。
    ``urls`` 是归一化后的范围（AGENTS #5），``params`` 是本次生效的校验参数——
    两者都是「提交即冻结」的输入，落进运行目录的 manifest.json 后不可再改。
    ``chunks`` 是批量分块的大小序列（按 urls 顺序切分；单条=[1]），同样冻结。
    """
    manifest = {
        "schema": 4,
        "run_dir": str(run_dir),
        "source_file": str(source_file),
        "args_file": str(args_file),
        "out_path": str(out_path),
        "source_count": int(source_count),
        "single": bool(single),
        "runtime": dict(runtime or {}),
        "readiness": dict(readiness or {}),
        "readiness_fingerprint": str(readiness_fingerprint or ""),
        "readiness_checked_at": str(readiness_checked_at or ""),
        "urls": [str(u) for u in urls],
        "params": dict(params or {}),
        "chunks": [int(n) for n in (chunks or [])],
    }
    encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    manifest["sha256"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return manifest


def _job_retry_of(job_id: str) -> str:
    """读任务的 retry_of（jobs 表事实源）；manifest 信封只做记录。"""
    with Store() as st:
        row = st.get_job(job_id) or {}
    return str(row.get("retry_of") or "")


def _write_run_manifest(run_dir: Path, manifest: Dict[str, Any], job_id: str,
                        chunk: str = "") -> None:
    """把本次任务的输入信封写进运行目录（不可变的复查交付物）。

    SQLite 仍是任务管理事实源；这个文件让「重启/异常退出后这次任务用了什么
    输入、写到哪」不用翻库也能逐项对出。``inputs`` 是提交时冻结的 manifest
    （带 sha256）；job/owner/chunk/generation 是执行身份，不属于冻结范围。
    重试共用执行目录以恢复已完成块；每个 job 的事件与失败清单写入独立 timeline_dir。
    """
    envelope = {
        "schema": 1,
        "job_id": job_id,
        "owner_pid": os.getpid(),
        "chunk": chunk,
        "generation": 1,
        "retry_of": _job_retry_of(job_id),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "inputs": manifest,
    }
    try:
        (run_dir / "manifest.json").write_text(
            json.dumps(envelope, ensure_ascii=False, indent=1),
            encoding="utf-8", newline="\n")
    except OSError:
        pass


def _write_run_logs(args_path: Optional[Path], stdout: Any, stderr: Any) -> None:
    """Gradle 全量输出落进运行目录；结果体里只留尾部，完整版在这里。"""
    if args_path is None:
        return
    base = Path(args_path).parent
    try:
        base.mkdir(parents=True, exist_ok=True)
        (base / "stdout.log").write_text(str(stdout or ""), encoding="utf-8", newline="\n")
        (base / "stderr.log").write_text(str(stderr or ""), encoding="utf-8", newline="\n")
    except OSError:
        pass


def _manifest_error(manifest: Any) -> str:
    if not isinstance(manifest, dict):
        return "JVM 任务缺少不可变 manifest"
    required = {
        "schema", "run_dir", "source_file", "args_file", "out_path",
        "source_count", "single",
        "runtime", "readiness",
        "readiness_fingerprint", "readiness_checked_at", "urls", "params",
        "chunks",
    }
    missing = sorted(required - set(manifest))
    if missing or manifest.get("schema") != 4:
        detail = "缺少字段：%s" % ", ".join(missing) if missing else "schema 不是 4"
        return "JVM 任务 manifest 结构不受支持：%s" % detail
    if not isinstance(manifest.get("runtime"), dict) or not isinstance(manifest.get("readiness"), dict):
        return "JVM 任务 manifest 结构不受支持：runtime/readiness 不是对象"
    if not isinstance(manifest.get("urls"), list) or not isinstance(manifest.get("params"), dict):
        return "JVM 任务 manifest 结构不受支持：urls/params 形状不对"
    source_count = manifest.get("source_count")
    urls = manifest["urls"]
    chunks = manifest["chunks"]
    if type(source_count) is not int or source_count <= 0:
        return "JVM 任务 manifest 结构不受支持：source_count 必须是正整数"
    if len(urls) != source_count or any(not isinstance(url, str) or not url for url in urls):
        return "JVM 任务 manifest 结构不受支持：urls 与 source_count 不一致"
    if (not isinstance(chunks, list) or not chunks or
            any(type(size) is not int or size <= 0 for size in chunks) or
            sum(chunks) != source_count):
        return "JVM 任务 manifest 结构不受支持：chunks 与 source_count 不一致"
    if bool(manifest.get("single")) != (source_count == 1):
        return "JVM 任务 manifest 结构不受支持：single 与 source_count 不一致"
    missing_params = sorted({"keyword", "check_timeout", "concurrency", "depth"}
                              - set(manifest["params"]))
    if missing_params:
        return "JVM 任务 manifest 缺少执行参数：%s" % ", ".join(missing_params)
    expected = str(manifest.get("sha256") or "")
    if not expected:
        return "JVM 任务 manifest 缺少 sha256"
    body = dict(manifest)
    body.pop("sha256", None)
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    actual = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    if actual != expected:
        return "JVM 任务 manifest 校验失败：提交后的执行输入被修改"
    return ""


def _write_args(keyword: str, timeout: int, concurrency: int,
                out_path: Path, source_file: Path, depth: str = "search",
                args_path: Optional[Path] = None) -> None:
    """把批量校验参数写进启动器的参数文件（Launcher 的唯一参数入口）。

    参数文件里的键是**启动器的契约**（`timeout=` / `keyword=` / `depth=`），与设置里的
    键（`jvm.check_timeout`）同名不同字面量——翻译只在这一处。
    """
    st_conf = settings_store.load().get("jvm", {})
    repo = st_conf.get("app_repo", "").strip()
    if not repo:
        raise HTTPException(400, "JVM 校验未配置：设置里缺少 App 源码目录")
    lines = [
        "# 由后端 /api/jvm/run 生成（手工校验时也可自己改）",
        "file=%s" % source_file.as_posix(),
        "keyword=%s" % keyword,
        "out=%s" % out_path.as_posix(),
        "timeout=%d" % timeout,
        "concurrency=%d" % concurrency,
        # 深度也进参数文件（Launcher 读它转发给 --depth）。**不硬编码 search**：
        # 设置里选了什么就跑什么，批量校验结论里的 stage 才与实际一致
        "depth=%s" % depth,
    ]
    # newline="\n" 是必须的：这是 **git 跟踪的文件**，而 write_text 在 Windows 上
    # 把 \n 翻成 \r\n——跑一次批工作区就脏一次（内容与 HEAD 逐字节相同，只差行尾，
    # git diff 连内容都不显示，只在 git add 时冒一句 warning）。
    target = args_path or _args_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _write_manifest_args(manifest: Dict[str, Any], out_path: Path,
                         source_file: Path, args_path: Path) -> None:
    params = manifest["params"]
    _write_args(str(params["keyword"]), int(params["check_timeout"]),
                int(params["concurrency"]), out_path, source_file,
                str(params["depth"]), args_path=args_path)


def _export_sources_file(st, urls: Optional[List[str]] = None,
                         filt: Optional[Dict[str, Any]] = None,
                         dest_path: Optional[Path] = None) -> Path:
    """把管理库在用源导出成 JVM 侧可吃的 JSON 文件（与 S1 手工导出同一形状）。

    **三种范围，顺序即优先级**：

    1. `urls` 非空 —— 只导出这几条（列表页勾选的源）。**两边都先 `_normalize_url` 再比**
       （AGENTS #5）：前端给的是库里的 `source_url`，而这里读的是源 JSON 里
       `bookSourceUrl` 的原文——不归一就会一条都匹配不上，而表现是「跑完了但列没变」，
       不报错。**匹配按源身份，fragment 保留**：同站不同署名的两条源在库里就是两条。
    2. `filt` 非空 —— 当前筛选命中的全部源（复用 `Store.export_by_filter`，不受分页限制）。
       形状与 `POST /api/export` 的 `filter` 一致（同一个前端对象直接递过来）。
    3. 都没有 —— 全部在用源。
    """
    from core.jvm_debug import apply_proxy_header
    from core.proxy_policy import proxy_for_source

    want = {_normalize_url(u) for u in (urls or []) if str(u or "").strip()}
    if want:
        views = st.export_sources()
    elif filt:
        views = st.export_by_filter(
            source_type=(int(filt["type"]) if filt.get("type") not in (None, "") else None),
            result=filt.get("result") or [],
            q=str(filt.get("q") or ""),
            only_enabled=bool(filt.get("only_enabled")),
            user_tag=filt.get("tag") or [],
        )
    else:
        views = st.export_sources()
    checks = st.checks_map()
    out = []
    for view in views:
        # 停用源不进校验范围（勾到它时提交入口会报「没匹配上」）。
        if not view.get("enabled", 1):
            continue
        # `export_sources()` 给的是**解析好的书源对象**（`Store._source_view` 的输出，
        # 已并入 group_name/user_tags），不是带 `raw_json` 的包装。
        # 原先是 `raw = view.get("raw_json")`（恒为 None）→ `d = raw` → `d.get(...)`：
        # **任何有在用源的库都会在这里抛异常**（实测：真库副本上 TypeError）。
        # 之前没暴露，是因为它的测试把这个函数整个打桩了、而历史上的批量是走 CLI + 导出
        # 文件那条路（库里那几千条 jvm_check 结论不是这个端点写的）。
        d = view
        if want and _normalize_url(str(d.get("bookSourceUrl") or "")) not in want:
            continue
        # 导出完整源对象。白名单筛字段会把 jsLib / enabledCookieJar / charset 等
        # 规则依赖的字段漏掉——表现为「调试正常、校验报错」（如 jsLib 里定义的
        # bhost() 在 searchUrl 里被引用却未注入）。d 本就是 _source_view 的完整书源对象。
        row = dict(d)
        latest = checks.get(_normalize_url(str(d.get("bookSourceUrl") or ""))) or {}
        row["proxy_required"] = latest.get("proxy_required")
        # 代理走源的 header（App 唯一认的注入点，十-3）。**逐源判**：配了代理不等于
        # 每个源都该走它——「需翻墙 且 代理可用」才注入，其余直连（`core.proxy_policy`）。
        out.append(apply_proxy_header(row, proxy_for_source(row)))
    # **必须绝对路径**：这两个路径是写给**另一个进程**用的——启动器会 `pushd` 到
    # App 仓库根再跑 Gradle，测试 JVM 的 CWD 就是那里。相对路径于是解析到
    # `<App 仓库>/data/...`：轻则后端 `out_path.exists()` 找不到（报「启动器没有
    # 产出结果文件」），重则**往 App 仓库里写目录**——那是零入侵红线（AGENTS 的
    # 「App 仓库 git status 必须为空」）。`core.paths.data_dir()` 是仓库自己的解析口。
    probe_dir = data_dir() / "app_probe"
    path = dest_path or (probe_dir / "jvm_batch.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8", newline="\n")
    return path


def _tail_process_output(value: Any, limit: int = 4000) -> str:
    """把子进程输出收敛成可放进任务结果的文本尾部。"""
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return str(value).strip()[-limit:]


def _run_gradle(timeout_min: int = 90, args_path: Optional[Path] = None,
                runtime: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """调启动器批量校验（阻塞直到 Gradle 退出）。保留退出码和输出尾部。

    以前这里只返回整数。Gradle 在测试 JVM 启动前失败时，调用方只能知道结果文件
    不存在，真正的 wrapper/native-platform 错误被丢掉。

    **env 用提交时冻结的 runtime**（`process_environment({"ok": True, "runtime": ...})`）：
    排队后用户改了设置或 SDK，这次 Gradle 仍按提交时的环境跑——一致性由构造保证。
    （原先的 runtime snapshot 对拍与相位观察随直起一起退场：那个机制存在的理由是
    校验「dump 引用的环境」与实际 JVM 是否漂移，dump 机制已删。）
    """
    exe = _launcher()
    if not runtime:
        raise ValueError("JVM runtime 快照缺失，拒绝使用后端进程环境启动")
    env = process_environment({"ok": True, "runtime": runtime})
    env.update({
           # **必须显式告诉它参数文件在哪**：不给就退回「挨着启动器找」，那里没有，
           # 于是启动器打印一句「跳过」之后什么都不跑（一次看不出来的空跑）
           "LEGADO_APPSERVICE_ARGS": str(args_path or _args_file())})
    proc = subprocess.Popen(
        ["cmd", "/c", str(exe), ":app:testAppDebugUnitTest",
         "--tests", "io.legado.app.service.ValidateServiceLauncher", "--rerun"],
        cwd=str(_AGSVC), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, errors="replace",
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout_min * 60)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        timed_out = True
    _write_run_logs(args_path, stdout, stderr)
    if timed_out:
        return {
            "exit": None,
            "stdout": _tail_process_output(stdout),
            "stderr": _tail_process_output(stderr),
            "error": "Gradle 运行超过 %d 分钟" % timeout_min,
        }
    result = {
        "exit": proc.returncode,
        "stdout": _tail_process_output(stdout),
        "stderr": _tail_process_output(stderr),
    }
    return result


def _normalize_gradle_result(raw: Any) -> Dict[str, Any]:
    """兼容旧调用方/测试桩返回整数，同时统一真实执行结果形状。"""
    if isinstance(raw, dict):
        result = dict(raw)
        result["stdout"] = _tail_process_output(result.get("stdout"))
        result["stderr"] = _tail_process_output(result.get("stderr"))
        return result
    return {"exit": raw, "stdout": "", "stderr": ""}


def _gradle_failure_reason(result: Dict[str, Any]) -> str:
    """生成能直接指导排查的 Gradle 失败原因。"""
    code = result.get("exit")
    pieces = ["启动器没有产出结果文件"]
    if code is not None:
        pieces.append("Gradle 退出码 %s" % code)
    if result.get("error"):
        pieces.append(str(result["error"]))
    for label, key in (("stderr", "stderr"), ("stdout", "stdout")):
        text = str(result.get(key) or "").strip()
        if text:
            pieces.append("Gradle %s 尾部：\n%s" % (label, text))
    pieces.append("请先看上面的 Gradle 输出，再处理启动环境")
    return "\n".join(pieces)


def _source_routes(source_file: str) -> Dict[str, str]:
    """从导出源文件读每个 URL 的**实际**路由（header 里真有 proxy 键才算走代理）。

    不能用子串猜：脚本 header 读不出代理，普通头的值里也可能出现 "proxy"。
    判据与 `apply_proxy_header` 同一个（`core.jvm_debug.applied_proxy`）。
    """
    try:
        data = json.loads(Path(source_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: Dict[str, str] = {}
    for src in data if isinstance(data, list) else []:
        if not isinstance(src, dict):
            continue
        out[_normalize_url(str(src.get("bookSourceUrl") or ""))] = (
            "proxy" if applied_proxy(src) else "direct")
    return out


def _annotate_routes(rows: List[Dict[str, Any]], source_file: str) -> None:
    routes = _source_routes(source_file)
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        url = _normalize_url(str(row.get("url") or ""))
        if url not in routes:
            continue
        route = routes[url]
        row["route"] = route
        row.setdefault("attempts", [{"route": route,
                                     "result": str(row.get("state") or "")}])


def _read_args_values(args_path: Optional[Path]) -> Dict[str, str]:
    if args_path is None:
        return {}
    try:
        lines = Path(args_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    out: Dict[str, str] = {}
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def _run_proxy_retry(rows: List[Dict[str, Any]], *, source_file: str,
                     args_path: Optional[Path],
                     runtime: Dict[str, Any]) -> List[Dict[str, Any]]:
    """直连失败后，仅把传输失败的源用代理重跑一次，并合并 attempts。"""
    from core.jvm_debug import apply_proxy_header
    from core.proxy_policy import retry_proxy, transport_failure

    if not source_file or args_path is None:
        return rows
    failed = {_normalize_url(str(r.get("url") or "")) for r in rows
              if isinstance(r, dict) and transport_failure(
                  r.get("error") or r.get("reason") or "")}
    if not failed:
        return rows
    proxy = retry_proxy()
    if not proxy:
        return rows
    try:
        sources = json.loads(Path(source_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return rows
    subset = []
    for src in sources if isinstance(sources, list) else []:
        if not isinstance(src, dict):
            continue
        url = _normalize_url(str(src.get("bookSourceUrl") or ""))
        if url not in failed:
            continue
        patched = apply_proxy_header(src, proxy)
        # 脚本 header（@js:/<js>）注入不进去：重跑仍是直连，不能记 proxy。
        if applied_proxy(patched):
            subset.append(patched)
    if not subset:
        return rows

    base = Path(args_path).parent
    pass2_src = base / "sources_pass2.json"
    pass2_out = base / "results_pass2.jsonl"
    pass2_args = base / "args_pass2.properties"
    pass2_src.write_text(json.dumps(subset, ensure_ascii=False, indent=1),
                         encoding="utf-8", newline="\n")
    values = _read_args_values(args_path)
    _write_args(values.get("keyword", ""), int(values.get("timeout", 60) or 60),
                int(values.get("concurrency", 1) or 1), pass2_out, pass2_src,
                values.get("depth", "search"), args_path=pass2_args)
    try:
        result = _normalize_gradle_result(
            _run_gradle(args_path=pass2_args, runtime=runtime))
    except Exception:
        return rows
    if int(result.get("exit") or 0) != 0 or not pass2_out.exists():
        return rows
    pass2_rows = _read_results(pass2_out)
    _annotate_routes(pass2_rows, str(pass2_src))
    by_url = {_normalize_url(str(r.get("url") or "")): r for r in pass2_rows
              if isinstance(r, dict)}
    merged: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            merged.append(row)
            continue
        url = _normalize_url(str(row.get("url") or ""))
        second = by_url.get(url)
        if second is None:
            merged.append(row)
            continue
        # 路由以 pass2 源文件里**实际存在的 proxy 键**为准（`_annotate_routes` 已判）。
        actual = str(second.get("route") or "direct")
        second["attempts"] = [
            {"route": "direct", "result": "transport_error"},
            {"route": actual, "result": str(second.get("state") or "")},
        ]
        merged.append(second)
    return merged


def finalize_rows(rows: List[Dict[str, Any]], *, source_file: str,
                    args_path: Optional[Path], runtime: Dict[str, Any],
                    runtime_fingerprint: str) -> List[Dict[str, Any]]:
    _annotate_routes(rows, source_file)
    rows = _run_proxy_retry(rows, source_file=source_file, args_path=args_path,
                            runtime=runtime)
    for row in rows:
        if isinstance(row, dict):
            row["runtime_fingerprint"] = runtime_fingerprint
    return rows


def _read_results(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if text.lstrip().startswith("["):
        return json.loads(text)
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def _record_failures(timeline_dir: Optional[Path], rows: List[Dict[str, Any]],
                     chunk: str = "") -> None:
    """把这一批结论里的失败源记进运行目录的失败清单（**在产生处写一次**）。

    消费端（时间线面板）因此不必每拍重扫各块 ``results.jsonl``——那些行我们
    刚读进内存，重扫是把已知的事重算。
    """
    run_events.record_failures(timeline_dir, rows, chunk)


def _write_meta(rows: List[Dict[str, Any]]) -> str:
    """结论写 meta（jvm_check:<batch>:<url>），幂等。返回 batch id。"""
    batch = time.strftime("%Y%m%d_%H%M%S")
    with Store() as st:
        for r in rows:
            url = _normalize_url(str(r.get("url", "") or ""))
            if not url:
                continue
            st.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                ("jvm_check:%s:%s" % (batch, url), json.dumps(r, ensure_ascii=False)))
        st.conn.commit()
    return batch


#: 进度轮询间隔（秒）。测试会把它调小来驱动轮询。
_PROGRESS_POLL_INTERVAL = 1.0


#: Kotlin 侧对单次 op 时长没有上限，客户端等待是唯一护栏，没有它会挂死连接
_DAEMON_SOCKET_TIMEOUT_CAP = 5400

#: 排队耗时的上报阈值（秒）：低于它就当没排队。无并发时 lane 等待是毫秒级，每次都来一条
#: 「任务排队完成（0 秒）」只是噪声——时间线要留的是真发生过的等待。
_QUEUE_NOTICE_MIN_SEC = 0.5

#: 块内输出停滞看门狗：results 文件这么久没长一行就断定引擎停摆，主动断掉。
#: 3× 每源预算是给慢站留的余量（真要 60 秒/源的站不该被误伤），封顶 120 秒。
_STALL_FACTOR = 3
_STALL_CAP_SEC = 120
#: 停滞采样间隔。文件大小是单调的，采样丢了中间态也没关系。
_STALL_POLL_SEC = 5.0
#: 隔离重跑（单源块）的 socket 等待 = 每源预算 + 这个余量。
_REMEDIAL_WAIT_MARGIN_SEC = 30


def _watch_output_stall(watch_path: Path, stall_sec: float, stop: threading.Event,
                        abort, interval: float = _STALL_POLL_SEC,
                        is_cancelled=None, why: Optional[Dict[str, bool]] = None) -> None:
    """盯 results 文件：连续 ``stall_sec`` 秒一行都没长就触发一次 ``abort()``。

    Kotlin 侧每写完一条源就 flush，文件不长了就是引擎停摆——不管是源挂死还是
    引擎假死，客户端等满 socket 上限（最坏 11 分钟/块）不如现在就断（2026-10-05
    实测：enmuku 一条源把块挂了 11 分钟，24 条已完成的结论干等着）。
    文件还没出现时不算停滞（引擎可能在启动），那段的兜底是 socket 等待上限。
    ``why`` 由调用方传入用于记录触发原因（stalled / cancelled）；``abort``
    只应触发一次，触发后本线程退出。
    """
    last_size = -1
    last_change = time.monotonic()
    while not stop.wait(interval):
        if is_cancelled is not None and is_cancelled():
            if why is not None:
                why["cancelled"] = True
            abort()
            return
        try:
            size = watch_path.stat().st_size
        except OSError:
            continue
        if size != last_size:
            last_size = size
            last_change = time.monotonic()
            continue
        if time.monotonic() - last_change >= stall_sec:
            if why is not None:
                why["stalled"] = True
            abort()
            return


def _remaining_sources(chunk_rows: List[Dict[str, Any]],
                       results_path: Path) -> List[Dict[str, Any]]:
    """块里还没落结论的源。**两侧都归一**（AGENTS #5）：sources.json 里是
    ``bookSourceUrl`` 原文，results 行里是批量校验写回的 url——不归一就全部对不上，
    剩余源会被整块重跑一遍。"""
    done = set()
    try:
        text = results_path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            # 半行：看门狗掐断时可能留下的残尾，跳过——已完成的源不能跟着重跑
            continue
        done.add(_normalize_url(str(row.get("url") or "")))
    return [s for s in chunk_rows
            if _normalize_url(str(s.get("bookSourceUrl") or s.get("url") or ""))
            not in done]


def _unresponsive_row(src: Dict[str, Any], depth: str, reason: str) -> Dict[str, Any]:
    """隔离重跑里判死的源 → 结论行。state 用 ``timeout``（映射 ❓待验证）：
    引擎没给出结论，不诬源为坏；原因写明无响应，用户可照着复查。"""
    return {"url": str(src.get("bookSourceUrl") or src.get("url") or ""),
            "name": str(src.get("bookSourceName") or src.get("name") or ""),
            "state": "timeout", "stage": depth, "cost_ms": 0,
            "reason": reason}


def _merge_result_rows(base_path: Path, rows: List[Dict[str, Any]]) -> None:
    """把隔离重跑的结论并回块的 results.jsonl（原有行原样保留）。

    半行风险由 ``_read_results`` 兜（跳过残缺行）；合并后整文件重写，DONE 判据
    （整读通过）才成立。"""
    lines = []
    try:
        lines = [l for l in base_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        pass
    lines.extend(json.dumps(r, ensure_ascii=False) for r in rows)
    base_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8",
                         newline="\n")


def _tail_progress(job_id: str, out_path: Path, stop: threading.Event,
                   interval: float, cap: int = 0, base: int = 0) -> None:
    """批量校验期间把 results.jsonl 已落盘的完整行数当进度上报。

    Kotlin 侧每写完一条源就 flush（`ValidateService.kt` 的 writer 回调），数 ``\\n``
    就是「实际完成几条」，不是估的——这与「不编假进度」不冲突，编的是没有依据的数。
    文件还没出现（JVM 尚未写出第一条）时保持安静，不把 0 反复写库。
    分块执行时 ``base`` 是前面各块已完成条数（跨块累计）。
    """
    # 启动时的行数：重试会复用 run 目录，旧的结果文件本来就在——判「执行段开始了」
    # 必须看**比启动时多了一行**，不是「文件存在」。
    try:
        with open(out_path, "rb") as fh:
            started_lines = fh.read().count(b"\n")
    except OSError:
        started_lines = 0
    phase_pushed = False
    while not stop.wait(interval):
        try:
            with open(out_path, "rb") as fh:
                count = fh.read().count(b"\n")
        except OSError:
            continue
        # cap 钳的是**本块**的行数（防半行虚高），不是全局进度：钳在 done 上
        # 会把每一块都压回本块条数——实测全量批 145 块永远显示 25/3616
        # （2026-10-05 用户报告「进度和实际对不上」的根因）
        if cap and count > cap:
            count = cap
        done = base + count
        if done:
            runner.update_progress(job_id, done)
        if not phase_pushed and count > started_lines:
            # 执行段真的开始了：`starting_gradle` 是**启动**相位，而 Gradle 的一次
            # 阻塞调用能让它挂满整段执行（2026-10-09 实测「进度 150/400 仍写着
            # 启动 Gradle」）。判据是行数增长，不是「文件存在」。
            runner.update_phase(job_id, "running_validate")
            phase_pushed = True


def _execute_single_work(job_id: str, st: Store, prep: Dict[str, Any],
                          single: bool, args_path: Optional[Path],
                          out_path: Path, timeline_dir: Optional[Path],
                          runtime: Dict[str, Any],
                          tail_stop: threading.Event,
                          tail: threading.Thread,
                          source_file: str = "",
                          runtime_fingerprint: str = "") -> Dict[str, Any]:
    """单条校验的执行体：优先复用常驻 Validate JVM，失败回落 Gradle。

    结果仍从同一个 ``results.jsonl`` 读回并落库；调用方（``_single_work``）负责
    拿锁、起 tail、写信封与终态事件。
    """
    from backend.jobs import runner as job_runner

    execution_mode = "gradle_fallback"
    execution_note = "批量任务直接使用 Gradle"
    daemon_failure = ""
    gradle: Dict[str, Any] = {}
    daemon_response: Dict[str, Any] = {}

    # 单条校验优先复用常驻 Validate JVM。daemon 只负责执行，结果仍从同一个
    # results.jsonl 读回；准备态不完整时，daemon 失败不能偷偷再开 Gradle。
    if single and args_path is not None:
        try:
            from core import jvm_daemon

            job_runner.update_phase(job_id, "configuring")
            # 排队后的执行态复检随直起一起退场：daemon 的 boot 经 Gradle 必编译，
            # 永远跑当前源码，不存在「用旧字节码跑批」的失败模式。
            job_runner.update_phase(job_id, "running_validate")
            _engine_t0 = time.monotonic()
            daemon_response = jvm_daemon.run_validate(
                str(args_path),
                owner={"job_id": job_id, "chunk": "single"})
            _append_state(timeline_dir, 'engine', 'stage', stage="daemon_request", status="done", cost_sec=round(time.monotonic() - _engine_t0, 3), mode="daemon")
            daemon_code = daemon_response.get("code")
            if daemon_code != 0:
                raise jvm_daemon.DaemonError(
                    "daemon 返回 code=%s%s" %
                    (daemon_code,
                     ("：" + str(daemon_response.get("error"))
                      if daemon_response.get("error") else "")))
            if not out_path.exists():
                raise jvm_daemon.DaemonError(
                    "daemon 返回成功但没有产出结果文件")
            execution_mode = "daemon"
            execution_note = "单条校验复用常驻 Validate JVM"
        except Exception as exc:
            daemon_failure = "常驻 Validate JVM 未完成：%s" % exc
            try:
                out_path.unlink()
            except OSError:
                pass

    if execution_mode != "daemon":
        job_runner.update_phase(job_id, "starting_gradle")
        gradle = _normalize_gradle_result(
            _run_gradle(args_path=args_path, runtime=runtime)
            if args_path is not None else _run_gradle(runtime=runtime))
        code = gradle.get("exit")
        execution_note = (daemon_failure + "；已使用 Gradle 完成本次校验"
                          if daemon_failure else execution_note)
    else:
        code = daemon_response.get("code")

    if not out_path.exists():
        return dict(prep, **{"ok": False, "exit": code,
                            "reason": (_gradle_failure_reason(gradle)
                                       if gradle else
                                       "常驻 Validate JVM 没有产出结果文件"),
                            "execution_mode": execution_mode,
                            "execution_note": execution_note,
                            "gradle": gradle})
    # 执行结束：先停轮询再读结果。终值以解析出的 rows 为准——轮询数的是物理
    # 行，有残缺行被 _read_results 跳过时它比 rows 大，不能后写顶掉终值
    tail_stop.set()
    tail.join(5)
    job_runner.update_phase(job_id, "reading_results")
    rows = _read_results(out_path)
    rows = finalize_rows(rows, source_file=source_file, args_path=args_path,
                          runtime=runtime, runtime_fingerprint=runtime_fingerprint)
    _record_failures(timeline_dir, rows, "")
    job_runner.update_progress(job_id, len(rows))
    batch = _write_meta(rows)
    # **上一版结论的快照必须在落库之前读**：跑完再读，每条源都是 old == new，
    # 「这次变了什么」会永远答「没变」——那正是这个字段要回答的问题（同一处
    # 理由在 `ops.run_check_job` 里写着，两边必须同规矩）
    prev_checks = st.checks_map()
    # 结论同时按 checks 的口径落库（五档 / 星级 / 深度）——列表与筛选读的是
    # checks，不落这一步的话健康列会在撤掉本地引擎之后断供。
    # 映射与判据都在 core/jvm_health，**别在这里另写一份**。
    job_runner.update_phase(job_id, "saving_results")
    from core import jvm_health
    n_checks = jvm_health.store_checks(rows, batch=batch, store=st)
    # items 从**落库后的 checks** 取，而不是自己拿 rows 再算一遍五档/星级：
    # 前端列表读的就是那张表，这样两边天然一致（形状映射见 check_summary）
    names = {_normalize_url(str(r.get("url") or "")): str(r.get("name") or "")
             for r in rows}
    fresh = st.checks_map()
    items = check_items_from_checks(
        {u: fresh[u] for u in names if u in fresh}, names=names)
    dist = Counter(r.get("state") for r in rows)
    result = dict(prep, **{
        "ok": code == 0, "exit": code, "batch": batch,
        "count": len(rows), "dist": dict(dist), "checks": n_checks,
        "execution_mode": execution_mode,
        "execution_note": execution_note,
        # 结果体与**本地校验那条同形状**（前端单条校验两条路都读它）：
        # checked / items / transitions 是回填与摘要要的；cached 来自选源层
        # 的结论复用（命中则不导出、不跑），cached + fetched = 本次范围。
        "checked": len(items), "cached": int(prep.get("cached") or 0),
        "fetched": len(items),
        "transitions": summarize_transitions(prev_checks, items),
        "items": items[:ITEMS_LIMIT],
    })
    if code != 0:
        result["gradle"] = gradle
    if daemon_failure:
        result["daemon_fallback_reason"] = daemon_failure
    return result

@dataclass
class _BatchCtx:
    """一次批量执行的**不变上下文**：函数拆开后靠它传，不再靠闭包互传 15 个变量。"""

    job_id: str
    manifest: Dict[str, Any]
    run_dir: Optional[Path]
    timeline_dir: Optional[Path]
    out_path: Path
    args_path: Optional[Path]
    prep: Dict[str, Any]
    source_file_value: str
    st: Store
    cancelled: threading.Event
    batch: str = ""
    lane: Any = None
    queue_wait_sec: Optional[float] = None


@dataclass
class _Chunk:
    """一块的执行参数（每次循环新建一个）。"""

    idx: int
    total: int
    dir: Optional[Path]
    args: Optional[Path]
    out: Path
    base_done: int
    tail_stop: threading.Event
    tail: threading.Thread
    sources: int
    rows: Optional[List[Dict[str, Any]]]
    daemon_allowed: bool
    daemon_reason: str


def _chunk_report(ch: _Chunk, ok: bool, *, started: float,
                  daemon_failure: str = "", **extra: Any) -> Dict[str, Any]:
    """块执行报告**唯一形状**：五种早退与成功都走它，别处不再各写一份字典。"""
    return {"index": ch.idx, "ok": ok, "execution_mode": "daemon",
            "daemon_failure": daemon_failure,
            "cost_sec": round(time.monotonic() - started, 1), **extra}


def _chunk_work(ctx: _BatchCtx, ch: _Chunk) -> Dict[str, Any]:
    manifest = ctx.manifest
    job_id = ctx.job_id
    timeline_dir = ctx.timeline_dir
    cancelled = ctx.cancelled
    st = ctx.st
    batch = ctx.batch
    idx, total = ch.idx, ch.total
    chunk_dir, chunk_args, chunk_out = ch.dir, ch.args, ch.out
    base_done = ch.base_done
    tail_stop, tail = ch.tail_stop, ch.tail
    chunk_sources, chunk_rows = ch.sources, ch.rows
    daemon_allowed, daemon_reason = ch.daemon_allowed, ch.daemon_reason
    from core.jvm_debug import RUN_LOCK          # 测试按模块 patch 它，必须延迟 import

    from backend.jobs import runner as job_runner

    RUN_LOCK.acquire()
    # 块墙钟：每块耗时随环境变化，不能把推演当作性能结论。
    started = time.monotonic()
    per_source_budget = int(manifest["params"]["check_timeout"])
    try:
        if chunk_dir is not None:
            _write_run_manifest(chunk_dir, manifest, job_id,
                                chunk="%d/%d" % (idx + 1, total))
        # 块级 daemon 路径：与单条同形——省掉每块一次 Gradle+JVM 冷启动。
        daemon_failure = (daemon_reason if not daemon_allowed else "")
        daemon_response: Dict[str, Any] = {}
        daemon_mode = False
        stalled = False
        # 看门狗触发原因（stalled / cancelled）——except 里要读，必须在 try 外初始化
        watch_why: Dict[str, bool] = {}
        if daemon_allowed and chunk_args is not None:
            try:
                from core import jvm_daemon

                info = jvm_daemon.probe()
                if info is None:
                    raise jvm_daemon.DaemonError(
                        "daemon 探测未通过（未启动/忙/版本不符）")
                job_runner.update_phase(job_id, "running_validate")
                # socket 等待 = 每源预算 × 块源数 + 余量：Kotlin 侧对单次 op
                # 的时长没有上限，这是 daemon-only 批量路径的唯一护栏；超时即报告
                # 引擎失败，不把一次 daemon 故障放大成每块一次 Gradle 冷启动。
                per_source = int(jvm_daemon.validate_params_from_args(
                    chunk_args)["timeout"])
                wait = min(per_source * max(chunk_sources, 1) + 60,
                           _DAEMON_SOCKET_TIMEOUT_CAP)
                # 输出停滞看门狗，与进度尾随共用 tail_stop：daemon 调用一结束
                # 就停表——读结果/落库阶段文件不动，不停表会误杀引擎
                watcher = threading.Thread(
                    target=_watch_output_stall, daemon=True,
                    args=(chunk_out, min(_STALL_FACTOR * per_source,
                                         _STALL_CAP_SEC),
                          tail_stop, jvm_daemon.stop,
                          _STALL_POLL_SEC, cancelled.is_set, watch_why))
                watcher.start()
                try:
                    daemon_response = jvm_daemon.run_validate(
                        str(chunk_args), socket_timeout=wait,
                        owner={"job_id": job_id,
                               "chunk": "%d/%d" % (idx + 1, total),
                               "source_count": len(chunk_rows),
                               "source_name": str((chunk_rows or [{}])[0].get(
                                   "bookSourceUrl") or "")})
                finally:
                    tail_stop.set()
                daemon_code = daemon_response.get("code")
                if daemon_code != 0:
                    raise jvm_daemon.DaemonError(
                        "daemon 返回 code=%s%s" %
                        (daemon_code,
                         ("：" + str(daemon_response.get("error"))
                          if daemon_response.get("error") else "")))
                if not chunk_out.exists():
                    raise jvm_daemon.DaemonError(
                        "daemon 返回成功但没有产出结果文件")
                daemon_mode = True
            except Exception as exc:
                daemon_failure = "常驻 Validate JVM 未完成：%s" % exc
                if cancelled.is_set():
                    # 看门狗已掐断引擎调用，这里直接交还——不能再走回退，
                    # 否则取消要陪 Gradle 再跑一轮
                    return _chunk_report(ch, False, started=started,
                                         daemon_failure=daemon_failure,
                                         cancelled=True, reason="用户取消")
                if watch_why.get("stalled"):
                    # 半成品留着：里面是已完成源的结论，隔离阶段按行合并
                    stalled = True
                else:
                    # 半成品结果不能留给读结果阶段当真结论
                    try:
                        chunk_out.unlink()
                    except OSError:
                        pass
        if not daemon_mode and not stalled:
            why = daemon_failure or "常驻 Validate JVM 未执行"
            return _chunk_report(ch, False, started=started, daemon_failure=why,
                                 exit=1, reason=why)
        if daemon_mode:
            code = daemon_response.get("code")
        else:
            # daemon 看门狗已停止当前操作；后面只允许逐源隔离重跑，
            # 不再用 Gradle 把一次 daemon 故障放大成整批冷启动。
            code = 1
        if stalled and chunk_dir is not None and not cancelled.is_set():
            # 看门狗触发：重启引擎，剩余源逐条隔离重跑，再挂的判死——
            # 把「一条源挂死一块 11 分钟」压成「约 2 分钟、只付一次」
            job_runner.update_phase(job_id, "isolating_stall")
            _append_state(timeline_dir, 'chunk', 'stalled', index=idx, mode="daemon", reason="块内输出停滞，疑似慢源挂住引擎")
            iso = _isolate_stalled_chunk(
                ctx, chunk_rows or [], chunk_dir, chunk_out, base_done)
            if iso.get("ok"):
                daemon_mode = True
                daemon_response = {"code": 0}
                # 隔离重跑成功 = 本块已有完整结论，**上一次 Gradle 尝试的退出码
                # 不能再判它失败**：判失败会丢掉这一块的全部结论，并且按「环境级
                # 失败」把整批中止（2026-10-09 实测两批都死在这里——文件里明明有
                # 25 行结论，却报「没有产出结果文件」）
                code = 0
                daemon_failure = (daemon_failure + "；已隔离重跑剩余 %d 条"
                                  "（判死 %d 条）"
                                  % (iso.get("isolated", 0), iso.get("dead", 0)))
            elif iso.get("cancelled"):
                return _chunk_report(ch, False, started=started,
                                     daemon_failure=daemon_failure,
                                     cancelled=True, reason="用户取消")
            else:
                daemon_failure = (daemon_failure + "；隔离重跑未完成："
                                  + str(iso.get("note") or ""))
        if code != 0 or not chunk_out.exists():
            return _chunk_report(
                ch, False, started=started, daemon_failure=daemon_failure,
                exit=code, reason=(daemon_failure or "Validate daemon 没有产出结果文件"))
        # 读结果前先停本块轮询：终值以解析出的 rows 为准（理由同单条）
        tail_stop.set()
        tail.join(5)
        job_runner.update_phase(job_id, "reading_results")
        rows = _read_results(chunk_out)
        rows = finalize_rows(
            rows, source_file=ctx.source_file_value, args_path=chunk_args,
            runtime=dict(ctx.manifest.get("runtime") or {}),
            runtime_fingerprint=str(ctx.manifest.get("readiness_fingerprint") or ""))
        _record_failures(timeline_dir, rows, chunk_dir.name if chunk_dir else "")
        job_runner.update_progress(job_id, base_done + len(rows))
        job_runner.update_phase(job_id, "saving_results")
        from core import jvm_health
        jvm_health.store_checks(rows, batch=batch, store=st)
        # 块完成标记（文件即状态）：重试恢复据此跳过已完成块
        if chunk_dir is not None:
            (chunk_dir / "DONE").write_text("", encoding="utf-8")
        return _chunk_report(ch, True, started=started,
                             daemon_failure=daemon_failure, count=len(rows))
    finally:
        tail_stop.set()
        tail.join(5)
        RUN_LOCK.release()

def _isolate_stalled_chunk(ctx: _BatchCtx, chunk_rows: List[Dict[str, Any]],
                           chunk_dir: Path, chunk_out: Path,
                           base_done: int) -> Dict[str, Any]:
    """看门狗触发后的隔离重跑：重启引擎，剩余源**逐条**喂（1 源 = 1 块），
    socket 等待收紧到每源预算 + 余量；再挂的判死（state=timeout，原因写明
    无响应）。一条挂死源的总代价从「挂满整块等待」压成约 2 分钟、只付一次。

    daemon 是串行处理，挂死的 op 会占死队列——所以先 ``stop()`` 杀掉再
    ``prepare()``，探活通过才继续。结论并回块的 results.jsonl（原有行保留），
    后续读结果/落库/DONE 照常走。仅 manifest 路径可用（需要 per-chunk 目录）。
    """
    manifest = ctx.manifest
    timeline_dir = ctx.timeline_dir
    cancelled = ctx.cancelled
    job_id = ctx.job_id
    args_path = ctx.args_path
    job_runner = runner

    from core import jvm_daemon

    params = manifest["params"]
    keyword = str(params["keyword"])
    timeout = int(params["check_timeout"])
    concurrency = int(params["concurrency"])
    depth = str(params["depth"])
    try:
        jvm_daemon.stop()
        prep = jvm_daemon.prepare()
        if prep.get("outcome") not in ("ready", "started"):
            return {"ok": False,
                    "note": "引擎重启未就绪：%s" % (prep.get("reason")
                                                   or prep.get("outcome"))}
        _append_state(timeline_dir, 'engine', 'prepared', outcome=str(prep.get("outcome") or ""), reason="隔离重跑前的引擎重启")
    except Exception as exc:
        return {"ok": False, "note": "引擎重启失败：%s" % exc}
    remaining = _remaining_sources(chunk_rows, chunk_out)
    done_before = len(chunk_rows) - len(remaining)
    good: List[Dict[str, Any]] = []
    dead: List[Dict[str, Any]] = []
    for i, src in enumerate(remaining):
        if cancelled.is_set():
            return {"ok": False, "cancelled": True, "note": "用户取消，隔离中断"}
        iso_dir = chunk_dir / ("isolate-%02d" % (i + 1))
        iso_dir.mkdir(parents=True, exist_ok=True)
        iso_src = iso_dir / "sources.json"
        iso_out = iso_dir / "results.jsonl"
        iso_args = iso_dir / "args.properties"
        iso_src.write_text(json.dumps([src], ensure_ascii=False),
                           encoding="utf-8", newline="\n")
        _write_args(keyword, timeout, concurrency, iso_out, iso_src,
                    depth, args_path=iso_args)
        try:
            resp = jvm_daemon.run_validate(
                str(iso_args),
                socket_timeout=timeout + _REMEDIAL_WAIT_MARGIN_SEC,
                owner={"job_id": job_id,
                       "chunk": "%s/isolate-%02d" % (chunk_dir.name, i + 1),
                       "source_count": 1,
                       "source_name": str(src.get("bookSourceName") or "")})
            if resp.get("code") == 0 and iso_out.exists():
                rows = _read_results(iso_out)
                good.extend(rows)
                if not rows:
                    dead.append(_unresponsive_row(
                        src, depth, "引擎返回成功但没有产出结果"))
            else:
                dead.append(_unresponsive_row(
                    src, depth, "引擎返回失败：%s"
                    % str(resp.get("error") or ("code=%s" % resp.get("code")))))
        except Exception:
            # 单源 op 的等待就是每源预算 + 余量：到点判死，不二过——
            # 看门狗已经给过整块一次机会了
            if cancelled.is_set():
                return {"ok": False, "cancelled": True, "note": "用户取消，隔离中断"}
            dead.append(_unresponsive_row(src, depth, "引擎对该源无响应，已按超时跳过"))
        # 尾随线程已停（看门狗触发时停表），进度这里逐条显式推
        job_runner.update_progress(job_id, base_done + done_before
                                   + len(good) + len(dead))
    _merge_result_rows(chunk_out, good + dead)
    return {"ok": True, "isolated": len(remaining), "dead": len(dead)}


async def _prepare_chunk(ctx: _BatchCtx, idx: int, total: int,
                          chunk_rows: List[dict], base_done: int,
                          daemon_prepare: Dict[str, Any]) -> _Chunk:
    """准备一块：建目录/写清单、按需准备 daemon、起 tail、写 `chunk_started`。

    ``daemon_prepare`` 是**跨块共享**的一次性状态（原地更新）：第一块之前准备，
    之后复用；全部块已 DONE 的重试批一次都不准备。
    """
    chunk_dir = (ctx.run_dir / ("chunk-%02d" % (idx + 1))
                 if ctx.run_dir is not None else None)
    if chunk_dir is not None:
        chunk_dir.mkdir(parents=True, exist_ok=True)
        chunk_src = chunk_dir / "sources.json"
        chunk_out = chunk_dir / "results.jsonl"
        chunk_args = chunk_dir / "args.properties"
        chunk_src.write_text(json.dumps(chunk_rows, ensure_ascii=False),
                             encoding="utf-8", newline="\n")
        _write_manifest_args(ctx.manifest, chunk_out, chunk_src, chunk_args)
    else:
        chunk_out, chunk_args = ctx.out_path, ctx.args_path
    # 块级仍只读探测，是 daemon 中途死掉或变忙时的安全网。
    if chunk_args is not None and not daemon_prepare:
        runner.update_phase(ctx.job_id, "starting_daemon")
        _prepare_t0 = time.monotonic()
        prepared = await run_in_threadpool(_prepare_daemon, ctx.timeline_dir)
        daemon_prepare.clear()
        daemon_prepare.update(prepared)
        _append_state(ctx.timeline_dir, 'engine', 'prepared', outcome=str(daemon_prepare.get("outcome") or ""), reason=str(daemon_prepare.get("reason") or ""), cost_sec=round(time.monotonic() - _prepare_t0, 1))
    daemon_allowed = daemon_prepare.get("outcome") in ("ready", "started")
    daemon_reason = ("" if daemon_allowed
                     else str(daemon_prepare.get("reason") or ""))
    tail_stop = threading.Event()
    tail = threading.Thread(
        target=_tail_progress, name="jvm-progress-tail",
        args=(ctx.job_id, chunk_out, tail_stop, _PROGRESS_POLL_INTERVAL,
              len(chunk_rows), base_done), daemon=True)
    tail.start()
    _append_state(ctx.timeline_dir, 'chunk', 'running', index=idx, total=total, count=len(chunk_rows), mode="daemon" if daemon_allowed else "unavailable", reason=daemon_reason[:300] if daemon_reason else "")
    return _Chunk(idx=idx, total=total, dir=chunk_dir, args=chunk_args,
                  out=chunk_out, base_done=base_done, tail_stop=tail_stop,
                  tail=tail, sources=len(chunk_rows), rows=chunk_rows,
                  daemon_allowed=daemon_allowed, daemon_reason=daemon_reason)


async def _run_batch(ctx: _BatchCtx) -> Dict[str, Any]:
    """批量执行：按 `manifest["chunks"]` 切块、逐块跑，返回汇总结果体。"""
    from backend.jobs import runner as job_runner

    job_id = ctx.job_id
    manifest = ctx.manifest
    run_dir = ctx.run_dir
    timeline_dir = ctx.timeline_dir
    source_file_value = ctx.source_file_value
    queue_wait_sec = ctx.queue_wait_sec
    st = ctx.st
    lane = ctx.lane
    cancelled = ctx.cancelled

    from backend.jobs import runner as job_runner

    rows_all = (json.loads(Path(source_file_value).read_text(encoding="utf-8"))
                if source_file_value else [])
    sizes = manifest["chunks"]
    chunks: List[List[dict]] = []
    pos = 0
    for n in sizes:
        chunks.append(rows_all[pos:pos + n])
        pos += n

    if run_dir is not None:
        _write_run_manifest(run_dir, manifest, job_id)
    batch_t0 = time.monotonic()
    _append_state(timeline_dir, 'job', 'running', chunks=len(chunks), sources=len(rows_all))
    if queue_wait_sec is not None and queue_wait_sec >= _QUEUE_NOTICE_MIN_SEC:
        _append_state(timeline_dir, 'engine', 'stage', stage="queue_wait", status="done", cost_sec=queue_wait_sec)
    job_runner.update_phase(job_id, "preparing_engine")
    # **上一版结论的快照必须在落库之前读**：跑完再读，每条源都是 old == new，
    # 「这次变了什么」会永远答「没变」（与单条同规矩，理由见 ops.run_check_job）
    prev_checks = st.checks_map()
    batch = _write_meta([])
    ctx.batch = batch
    chunk_reports: List[Dict[str, Any]] = []
    all_rows: List[dict] = []
    base_done = 0
    abort_reason = ""
    daemon_prepare: Dict[str, Any] = {}
    for idx, chunk_rows in enumerate(chunks):
        if idx > 0:
            # 块间交还 lane：调试优先执行；随后先续跑本批，再轮到后提交的批量任务。
            lane.release()
            await lane.acquire("batch_resume", job_id)
        if cancelled.is_set():
            abort_reason = abort_reason or "用户取消，剩余块未启动"
            break
        chunk_dir = (run_dir / ("chunk-%02d" % (idx + 1))
                     if run_dir is not None else None)
        if chunk_dir is not None and _chunk_completed(chunk_dir):
            # 重试恢复：DONE 标记在 → 该块结论已在库，只汇总不重跑
            rows = _read_results(chunk_dir / "results.jsonl")
            all_rows.extend(rows)
            base_done += len(rows)
            job_runner.update_progress(job_id, base_done)
            _append_state(timeline_dir, 'job', 'resumed', index=idx, count=len(rows))
            chunk_reports.append({"index": idx, "ok": True,
                                  "count": len(rows), "resumed": True})
            continue
        ch = await _prepare_chunk(ctx, idx, len(chunks), chunk_rows,
                                  base_done, daemon_prepare)
        work = asyncio.create_task(run_in_threadpool(_chunk_work, ctx, ch))
        try:
            report = await asyncio.shield(work)
        except asyncio.CancelledError:
            # 取消不能绕过仍在跑的块线程：等它收尾再传播（与单条同规矩）
            cancelled.set()
            report = await asyncio.shield(work)
            chunk_reports.append(report)
            abort_reason = "用户取消，剩余块未启动"
            break
        chunk_reports.append(report)
        _append_state(timeline_dir, "chunk",
                      "done" if report.get("ok") else "failed",
                      index=idx, mode=str(report.get("execution_mode") or ""),
                      count=int(report.get("count") or 0),
                      cost_sec=report.get("cost_sec"),
                      reason=(str(report.get("reason") or "")[:300]
                              if not report.get("ok") else ""))
        if cancelled.is_set():
            abort_reason = abort_reason or "用户取消，剩余块未启动"
            break
        if not report.get("ok"):
            # daemon/运行环境级失败：余下块不再启动——不是源的问题，
            # 别把它们也记成失败；已完成块的结论已在库
            abort_reason = ("第 %d/%d 块失败：%s"
                            % (idx + 1, len(chunks), report.get("reason") or ""))
            break
        all_rows.extend(_read_results(ch.out))
        base_done += int(report.get("count") or 0)

    if cancelled.is_set():
        # 批量取消**保留**运行目录：已完成块的 DONE/results 是重试恢复的依据
        _append_state(timeline_dir, 'job', 'cancelled')
        raise asyncio.CancelledError()

    # 终态事件只**落盘**（读它的地方是 backend/api/job_timeline，不再合并进结果）
    if abort_reason:
        _append_state(timeline_dir, 'job', 'failed', reason=abort_reason)
    else:
        _append_state(timeline_dir, 'job', 'done', count=len(all_rows), cost_sec=round(time.monotonic() - batch_t0, 1))

    return _summarize_batch(ctx, batch, chunk_reports, all_rows,
                            prev_checks, daemon_prepare, abort_reason,
                            batch_t0)


def _summarize_batch(ctx: _BatchCtx, batch: str,
                     chunk_reports: List[Dict[str, Any]],
                     all_rows: List[dict], prev_checks: Dict[str, Any],
                     daemon_prepare: Dict[str, Any], abort_reason: str,
                     batch_t0: float) -> Dict[str, Any]:
    """批量结果体组装（与单条同形状）+ 成功时清执行产物。"""
    names = {_normalize_url(str(r.get("url") or "")): str(r.get("name") or "")
             for r in all_rows}
    fresh = ctx.st.checks_map()
    items = check_items_from_checks(
        {u: fresh[u] for u in names if u in fresh}, names=names)
    dist = Counter(r.get("state") for r in all_rows)
    # 块级执行方式统计。混合时保留历史值，差额写进 execution_note。
    daemon_blocks = sum(1 for r in chunk_reports
                        if r.get("ok") and r.get("execution_mode") == "daemon")
    failed_blocks = sum(1 for r in chunk_reports if not r.get("ok"))
    result = dict(ctx.prep, **{
        "ok": not abort_reason, "exit": None if abort_reason else 0,
        "batch": batch, "count": len(all_rows), "dist": dict(dist),
        "checks": sum(r.get("count", 0) for r in chunk_reports if r.get("ok")),
        "execution_mode": "daemon",
        "execution_note": ("批量 daemon 执行：%d 块完成、%d 块失败"
                           % (daemon_blocks, failed_blocks)),
        "checked": len(items), "cached": int(ctx.prep.get("cached") or 0),
        "fetched": len(items),
        "transitions": summarize_transitions(prev_checks, items),
        "items": items[:ITEMS_LIMIT],
        "chunk_reports": chunk_reports,
        "daemon_chunks": daemon_blocks, "gradle_chunks": 0,
    })
    if daemon_prepare:
        # 仅投影有界两键：pid/port 等易变值不进结果。
        result["daemon_prepare"] = {
            "outcome": str(daemon_prepare.get("outcome") or "failed"),
            "reason": str(daemon_prepare.get("reason") or ""),
        }
    if abort_reason:
        result["reason"] = abort_reason
    # 成功**只清执行产物**（留事件与失败两本账）；失败/取消整目录保留——
    # 已完成块的 DONE/results 是重试恢复的依据。
    if result["ok"]:
        _trim_run_dir(ctx.run_dir)
    return result


def _chunk_completed(chunk_dir: Path) -> bool:
    """块完成判据（文件即状态）：DONE 标记在，且 results.jsonl 可整读。"""
    if not (chunk_dir / "DONE").is_file():
        return False
    try:
        _read_results(chunk_dir / "results.jsonl")
        return True
    except (OSError, ValueError):
        return False


def _prepare_daemon(timeline_dir: Optional[Path]) -> Dict[str, Any]:
    """批量开跑前准备 daemon；忙时有界等待（可见），失败则保留原因并停止本批。

    原先的执行态闸门（``execution_readiness``，拦「改了 Kotlin 不刷新 snapshot 就用
    旧字节码跑批」）随直起一起退场：daemon 的 boot 经 Gradle 必编译，永远跑当前源码。
    """

    def _notice(elapsed_sec: float) -> None:
        # 忙等待期间每 10 秒一条：用户看得见"在等引擎"，而不是进度条不动
        _append_state(timeline_dir, 'engine', 'waiting', elapsed_sec=elapsed_sec)

    try:
        from core import jvm_daemon

        return jvm_daemon.prepare(
            busy_wait_sec=jvm_daemon.DAEMON_BUSY_WAIT_SEC, on_wait=_notice)
    except Exception as exc:
        return {"outcome": "failed", "retryable": False, "reason": str(exc)}


@runner.register("jvm_run")
async def run_jvm_job(job_id: str, st: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """批量校验任务体。`payload`：`out_path`（结果文件）+ `prep`（预检里算好的摘要，原样回给前端）。

    **批量校验是分钟级的**（全量十几分钟），所以它是一条 job 而不是一个长 HTTP 请求：
    关掉页面、刷新、断网都不再让那十几分钟白等（结论本来就会落库，但界面从此知道
    它跑完了）。形状与本地校验那条 `check` 一样：POST /api/jobs → SSE 订阅。

    **锁在这个线程里拿、也在它里面放**：原来锁挂在 HTTP 处理函数上，客户端一断开
    Starlette 会取消那个协程，`finally` 就提前把锁放了，而 Gradle 还在跑——下一个请求
    立刻能进来踩同一份 `args.properties`（TODO 里记着的那处）。搬进任务体之后，取消
    最多把这条 job 记成 cancelled，锁仍跟着**执行它的线程**走（它跑完才放）。
    """
    from core.jvm_debug import RUN_LOCK

    # 执行只从提交时生成的 manifest 取输入/输出：参数、分块与运行身份全在清单里。
    # 没有清单就直接给一条可读失败——放它继续走只会在块线程里 KeyError。
    manifest = payload.get("manifest")
    if not isinstance(manifest, dict):
        return dict(payload.get("prep") or {}, **{
            "ok": False, "execution_mode": "unknown",
            "reason": "JVM 任务缺少 manifest：执行必须带清单"})
    manifest_reason = _manifest_error(manifest)
    run_dir_value = str(manifest.get("run_dir") or "").strip()
    run_dir = Path(run_dir_value) if run_dir_value else None
    timeline_dir_value = str(payload.get("timeline_dir") or "").strip()
    timeline_dir = Path(timeline_dir_value) if timeline_dir_value else run_dir
    if run_dir is None:
        out_path = data_dir() / "app_probe" / "jvm_results.jsonl"
        args_path = None
    else:
        out_path = Path(str(manifest.get("out_path") or run_dir / "results.jsonl"))
        args_path = Path(str(manifest.get("args_file") or run_dir / "args.properties"))
    prep = dict(payload.get("prep") or {})
    if manifest_reason:
        _cleanup_run_dir(run_dir)
        return dict(prep, **{"ok": False, "reason": manifest_reason,
                             "execution_mode": "unknown"})

    single = bool(manifest.get("single"))
    runtime = dict(manifest.get("runtime") or {})
    source_file_value = str(manifest.get("source_file") or "").strip()

    if run_dir is not None:
        # 重试的运行目录可能已被清理（成功/单条取消）：就地重建，旧块（若有）
        # 的 DONE/results 不受影响——那是重试恢复要扫的
        run_dir.mkdir(parents=True, exist_ok=True)
        if timeline_dir is not None:
            timeline_dir.mkdir(parents=True, exist_ok=True)
        if single and args_path is not None:
            params = (manifest.get("params") or {})
            _write_manifest_args(manifest, out_path,
                                Path(source_file_value or (run_dir / "sources.json")),
                                args_path)

    cancelled = threading.Event()
    # lane 等待只记录实际等待时间。
    queue_wait_sec: Optional[float] = None
    ctx = _BatchCtx(job_id=job_id, manifest=manifest, run_dir=run_dir,
                    timeline_dir=timeline_dir, out_path=out_path,
                    args_path=args_path, prep=prep,
                    source_file_value=source_file_value, st=st,
                    cancelled=cancelled)

    def _single_work() -> Dict[str, Any]:
        RUN_LOCK.acquire()
        tail_stop = threading.Event()
        tail = threading.Thread(
            target=_tail_progress, name="jvm-progress-tail",
            args=(job_id, out_path, tail_stop, _PROGRESS_POLL_INTERVAL,
                  int(manifest.get("source_count") or payload.get("total") or 0)),
            daemon=True)
        try:
            tail.start()
            # 任务信封：执行一开始就落盘。inputs 是提交时冻结的 manifest（带 sha256），
            # 信封上的 job/owner/chunk 是执行身份——崩溃后凭这个目录就能逐项对出
            # 「这次用了什么输入、写到哪」。
            if run_dir is not None:
                _write_run_manifest(run_dir, manifest, job_id)
            _append_state(timeline_dir, 'job', 'running')
            if queue_wait_sec is not None and queue_wait_sec >= _QUEUE_NOTICE_MIN_SEC:
                _append_state(timeline_dir, 'engine', 'stage', stage="queue_wait", status="done", cost_sec=queue_wait_sec)
            result = _execute_single_work(job_id, st, prep, single, args_path, out_path, timeline_dir,
                                        runtime, tail_stop, tail,
                                        str(manifest.get("source_file") or ""),
                                        str(manifest.get("readiness_fingerprint") or ""))
            # 终态事件在**读尾之前**落盘：时间线靠运行目录的文件，不再合并进结果
            _append_state(timeline_dir, "job", "done" if result.get("ok") else "failed",
                          reason=str(result.get("reason") or "")[:300])
            return result
        finally:
            # 早退路径（如 daemon 失败不回退）也从这里停轮询；set/join 可重入，
            # 成功路径上已经停过一次
            tail_stop.set()
            tail.join(5)
            RUN_LOCK.release()


    # jvm_run 自管 lane（runner._run 不再代持）：批量按块交还许可重排队
    lane = runner.lane("jvm")
    ctx.lane = lane
    queue_t0 = time.monotonic()
    await lane.acquire("batch", job_id)
    queue_wait_sec = round(time.monotonic() - queue_t0, 3)
    ctx.queue_wait_sec = queue_wait_sec
    try:
        if single:
            work = asyncio.create_task(run_in_threadpool(_single_work))
            try:
                result = await asyncio.shield(work)
            except asyncio.CancelledError:
                # 单条取消：结论没入库，执行产物没有复查价值；事件与失败仍留着
                # （取消的那一刻跑到哪一步，只有这两本账说得清）
                cancelled.set()
                await asyncio.shield(work)
                _trim_run_dir(run_dir)
                raise
            if result.get("ok"):
                _trim_run_dir(run_dir)
            return result
        try:
            return await _run_batch(ctx)
        except asyncio.CancelledError:
            # 批量取消**保留**运行目录：已完成块的 DONE/results 是重试恢复的依据
            cancelled.set()
            raise
    finally:
        lane.release()
