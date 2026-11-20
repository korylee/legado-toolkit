# -*- coding: utf-8 -*-
"""提示词的成绩单：哪一版提示词、哪一段、通过率多少。

    ./.venv/Scripts/python.exe scripts/prompt_metrics.py
    ./.venv/Scripts/python.exe scripts/prompt_metrics.py --limit 200

为什么要有它：改了提示词（`core/repair/suggest.py` 的 SECTIONS / SYSTEM_PROMPT）之后，
"变好了没有"不能靠感觉。这里把三份现成的账本连起来算：

- `llm.jsonl`（每次调用的 `step` / `prompt_hash` / token 用量）
- 任务行 `result_json.stages[]`（**引擎验收**的结论：`generate_source` 的四段）
- 事件账本里的 `stage_verified` / `stage_failed`

分组键是 `prompt_hash`——**自动版本轴**（整份 prompt 的哈希），改任何一段就换号。
所以它同时回答两件事：改这版有没有变好；哪一段（step）是瓶颈。

**只报事实，不给建议**：通过率低的版本不自动回退（提示词在代码里，回退=revert 提交）。

两条口径要写死（写错的报告比没有更有害）：
- 历史调用没有 `prompt_hash` 列（该列是 2026-10-30 才加的）→ 单独一档「无版本」，**不混进**
  「有版本」的统计里：混进去会让新旧口径互相染色，而读者看不出。
- `agent_loop`（AI 补全）那条链**没有引擎验收**（它的验收是后续那次调试，不在本任务里）
  → 只报调用条数，**不算通过率**，否则等于把「模型说可以」当成「通过」（AGENTS #3）。

用法举例：改完提示词跑几次生成，再跑本脚本，比较同一 step 两版 hash 的通过率与每次成本。
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import sys
from typing import Any, Dict, List, Optional, Tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.store import Store  # noqa: E402
from backend.jobs import run_events  # noqa: E402

#: 提示词里出现这一段就说明那一版带着"已知编码"知识（给人看的版本名，不改统计口径）
KNOWLEDGE_MARK = "【已知编码"


def _prompt_note(prompt: str) -> str:
    """给版本一个**人看得出**的短名（哈希本身没法 review）。"""
    marks = []
    if KNOWLEDGE_MARK in prompt:
        marks.append("含已知编码")
    if "【上一轮试过的" in prompt:
        marks.append("重试轮")
    return "、".join(marks)


def _llm_calls(run_dir: pathlib.Path) -> List[Dict[str, Any]]:
    """一次任务的模型调用账（一行一次调用；坏行跳过）。"""
    path = run_dir / run_events.LLM_NAME
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            rec = json.loads(text)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _stage_verdicts(result: Any) -> Dict[str, bool]:
    """这一段过没过——**引擎验收**的结论（不是快验、不是模型自评）。"""
    stages = (result or {}).get("stages") if isinstance(result, dict) else None
    out: Dict[str, bool] = {}
    for s in stages or []:
        if isinstance(s, dict) and s.get("stage"):
            out[str(s["stage"])] = bool(s.get("ok"))
    return out


def _tokens(rec: Dict[str, Any]) -> int:
    usage = rec.get("usage") or {}
    if not isinstance(usage, dict):
        return 0
    return int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)


def collect(limit: int = 100) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """扫最近的任务，把「一次调用」摊平成一行（带它那一段的验收结论）。"""
    rows: List[Dict[str, Any]] = []
    meta = {"agent_calls": 0, "jobs": 0}
    #: 先把要读的行**在连接里取完**再关库：`Store` 是上下文管理的，
    #: 出了 `with` 再读会撞上 `Cannot operate on a closed database`
    picked: List[Dict[str, Any]] = []
    with Store() as st:
        jobs = st.list_jobs(statuses=("done", "failed", "cancelled"), limit=limit)
        for job in jobs:
            kind = str(job.get("kind") or "")
            job_id = str(job.get("id") or "")
            if kind not in ("generate_source", "agent_loop"):
                continue
            # **取全量行**：`list_jobs` 只回轻量投影（不含 `result_json`），照它读段结论
            # 恒为空——成绩单会变成一张"判定 0"的假表。`get_job` 才是 `SELECT *`。
            full = st.get_job(job_id) or job
            picked.append({"kind": kind, "id": job_id, "result_json": full.get("result_json")})
    for job in picked:
        kind, job_id = job["kind"], job["id"]
        try:
            run_dir = _run_dir(kind, job_id)
        except Exception:                     # 目录算不出来就当这次没有账
            continue
        calls = _llm_calls(run_dir)
        if not calls:
            continue
        meta["jobs"] += 1
        if kind == "agent_loop":
            # 没有引擎验收：只计数，不算通过率（AGENTS #3）
            meta["agent_calls"] += len(calls)
            continue
        try:
            result = json.loads(job.get("result_json") or "{}")
        except (ValueError, TypeError):
            result = {}
        verdicts = _stage_verdicts(result)
        for rec in calls:
            step = str(rec.get("step") or rec.get("stage") or "")
            rows.append({
                "step": step,
                "hash": str(rec.get("prompt_hash") or ""),
                "passed": verdicts.get(step),
                "tokens": _tokens(rec),
                "note": _prompt_note(str(rec.get("prompt") or "")),
            })
    return rows, meta


def _run_dir(kind: str, job_id: str) -> pathlib.Path:
    """运行目录的约定在产它的那一侧（`run_dir_of`），这里不另拼路径。"""
    if kind == "generate_source":
        from backend.jobs.generate_source_job import run_dir_of
        return run_dir_of(job_id)
    from backend.jobs.agent_loop_job import run_dir_of
    return run_dir_of(job_id)


def report(rows: List[Dict[str, Any]]) -> str:
    """按 (step, hash) 分组出表。没有被验收的调用**单独一档**，不计入通过率。"""
    groups: Dict[Tuple[str, str], Dict[str, Any]] = collections.defaultdict(
        lambda: {"calls": 0, "judged": 0, "passed": 0, "tokens": 0, "note": ""})
    unknown = 0
    for r in rows:
        g = groups[(r["step"], r["hash"] or "")]
        g["calls"] += 1
        g["tokens"] += r["tokens"]
        if r["note"] and not g["note"]:
            g["note"] = r["note"]
        if r["passed"] is None:
            unknown += 1
            continue
        g["judged"] += 1
        if r["passed"]:
            g["passed"] += 1
    lines = [
        "提示词成绩单（按 prompt_hash 分版；通过率=引擎验收过的段里 通过/判定）",
        "",
        f"{'段':10}{'版本':10}{'调用':>6}{'判定':>6}{'通过':>6}{'通过率':>8}{'token/次':>10}  版本说明",
    ]
    for (step, h), g in sorted(groups.items(), key=lambda kv: (kv[0][0], -kv[1]["calls"])):
        rate = ("%5.0f%%" % (100.0 * g["passed"] / g["judged"])) if g["judged"] else "   —  "
        per = ("%8.0f" % (g["tokens"] / g["calls"])) if g["calls"] else "      — "
        lines.append(f"{step:10}{(h or '无版本'):10}{g['calls']:>6}{g['judged']:>6}"
                     f"{g['passed']:>6}{rate:>8}{per:>10}  {g['note']}")
    if not groups:
        lines.append("（没有可统计的调用：先跑一次 AI 生成）")
    notes: List[str] = []
    if unknown:
        notes.append(f"另有 {unknown} 次调用**没有段级验收结论**（段没跑完/任务中断），"
                     f"不计入通过率")
    notes.append("「无版本」= 加 prompt_hash 之前的历史调用，单独一档、不与新版本混算")
    lines.extend(["", *("- " + n for n in notes)])
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="提示词版本 × 段通过率（只读）")
    ap.add_argument("--limit", type=int, default=100, help="最多看多少条任务（默认 100）")
    args = ap.parse_args(argv)
    rows, meta = collect(limit=args.limit)
    print(report(rows))
    print(f"\n（扫了 {meta['jobs']} 个带账本的任务；AI 补全 {meta['agent_calls']} 次调用"
          f"没有引擎验收、只计数）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())