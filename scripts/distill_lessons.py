# -*- coding: utf-8 -*-
"""L2 蒸馏：从**已跑过的生成账本**里挖「某形态 → 某规则引擎通过」的候选经验。

它**只产出候选**，写到 `knowledge/proposed/lessons.proposed.json`（`status: proposed`），
**绝不自动进 `lessons.json`**。原因（项目红线）：
- 验收只认引擎（AGENTS #3）：候选是启发式挖出来的，噪声多，是否真有效要人用引擎 A/B；
- 不能把「我们的推断」当输入（AGENTS #11）：机器归纳的「形态→规则」会自我固化，
  必须人过一遍再落库。

数据来源（都是现成账本，不新增埋点）：
- 任务行 `result_json.stages[]`：引擎验收结论 + 落地规则（`fields[].rule`）；
- 运行目录的 `llm.jsonl`：这次调用看到的**大纲/提示词**（用来定「形态标记」）。

用法：
    ./.venv/Scripts/python.exe scripts/distill_lessons.py            # 扫最近 100 个任务
    ./.venv/Scripts/python.exe scripts/distill_lessons.py --limit 300 --min-support 2

判据（写死在下面，便于 review）：
- 只看**引擎 ok 的段**（失败段没有落地规则可学）；
- 「形态标记」= 规则选择器里的某个 class，且**该 class 在当次提示词大纲里出现过**
  （说明它真是这页的结构，不是模型瞎写的）。找不到标记的候选**不产出**——没有前提的
  经验会对所有页面生效，正是要避免的污染。
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional


ROOT = pathlib.Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import prompt_metrics as PM  # noqa: E402  复用「读运行目录 / llm.jsonl」的同一实现

KNOWLEDGE_DIR = ROOT / "knowledge"
PROPOSED_PATH = KNOWLEDGE_DIR / "proposed" / "lessons.proposed.json"

#: 选择器里取 class 名的最小长度：太短的（`x` / `a`）当标记会到处误命中。
_MIN_MARKER_LEN = 3


def _classes(rule: str) -> List[str]:
    """规则里出现的 class 名（`.foo` / `class.foo` / `tag.a.foo` 都归到 `foo`）。"""
    return re.findall(r"\.([A-Za-z_][\w-]*)", rule or "")


def _pick_marker(rule: str, prompt: str) -> str:
    """定「形态标记」：规则里的 class 中，**在提示词大纲里出现过**且最长的那个。

    要求在大纲里出现 = 它是这页真实存在的结构（模型写对了），不是编的。找不到给空串
    （调用方据此丢弃，不产出无前提的经验）。
    """
    toks = [t for t in _classes(rule) if len(t) >= _MIN_MARKER_LEN and t in prompt]
    return max(toks, key=len) if toks else ""


def _stage_rows(result: Any) -> List[Dict[str, Any]]:
    stages = (result or {}).get("stages") if isinstance(result, dict) else None
    return [s for s in (stages or []) if isinstance(s, dict)]


def distill(job_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """核心（纯函数，测试直接喂 fixtures）。每条 job_record: ``{id, result_json, run_dir}``。

    返回候选经验列表，按支持度降序。
    """
    buckets: Dict[tuple, Dict[str, Any]] = collections.defaultdict(lambda: {"count": 0})
    skipped_no_marker = 0
    for job in job_records:
        try:
            result = json.loads(job.get("result_json") or "{}")
        except (ValueError, TypeError):
            continue
        run_dir = job.get("run_dir")
        calls = PM._llm_calls(run_dir) if run_dir else []
        prompt_by_step: Dict[str, str] = {}
        for rec in calls:
            step = str(rec.get("step") or rec.get("stage") or "")
            if step:
                prompt_by_step[step] = str(rec.get("prompt") or "")
        for s in _stage_rows(result):
            if not s.get("ok"):
                continue                      # 只学引擎通过的段
            step = str(s.get("stage") or "")
            prompt = prompt_by_step.get(step, "")
            for f in s.get("fields") or []:
                if not isinstance(f, dict):
                    continue
                rule = str(f.get("rule") or "").strip()
                if not rule:
                    continue
                marker = _pick_marker(rule, prompt)
                if not marker:
                    skipped_no_marker += 1
                    continue
                field = str(f.get("field") or "")
                key = (step, field, marker, rule)
                b = buckets[key]
                b["count"] += 1
    out: List[Dict[str, Any]] = []
    for (step, field, marker, rule), b in sorted(
            buckets.items(), key=lambda kv: -kv[1]["count"]):
        out.append({
            "id": "proposed-%s-%s-%s" % (step, field, marker),
            "steps": [step],
            "markers": [marker],
            "scope": "shape",
            "tip": "本段（%s）在含 `%s` 的页面上，规则 `%s` 引擎通过。"
                   % (field or step, marker, rule),
            #: 自足的「为什么」：候选是归纳出来的，先写清依据；退役时另写原因。
            "why": "从 %d 条引擎通过的规则归纳：该形态页面用上述规则可通；"
                   "无这条时模型可能写别的容器/选择器。" % b["count"],
            "status": "proposed",
            "evidence": {"support": b["count"],
                         "observed": "该规则在引擎验收里通过（共 %d 次）" % b["count"]},
        })
    distill.last_skipped = skipped_no_marker  # 供 main 打印
    return out


def collect_jobs(limit: int = 100) -> List[Dict[str, Any]]:
    """从管理库取最近的 generate_source 任务，连同运行目录交出去。"""
    from core.store import Store

    picked: List[Dict[str, Any]] = []
    with Store() as st:
        for job in st.list_jobs(statuses=("done", "failed", "cancelled"), limit=limit):
            if str(job.get("kind") or "") != "generate_source":
                continue
            jid = str(job.get("id") or "")
            full = st.get_job(jid) or job
            try:
                run_dir = PM._run_dir("generate_source", jid)
            except Exception:
                run_dir = None
            picked.append({"id": jid, "result_json": full.get("result_json"),
                           "run_dir": run_dir})
    return picked


def _write_proposed(cands: List[Dict[str, Any]], out: pathlib.Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"version": 1, "lessons": cands},
                              ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="从生成账本蒸馏候选经验（只写 proposed，不生效）")
    ap.add_argument("--limit", type=int, default=100, help="最多看多少条任务（默认 100）")
    ap.add_argument("--min-support", type=int, default=1, help="至少被几条通过规则支持（默认 1）")
    ap.add_argument("--out", default=str(PROPOSED_PATH), help="候选输出路径")
    args = ap.parse_args(argv)

    jobs = collect_jobs(limit=args.limit)
    cands = [c for c in distill(jobs) if c["evidence"]["support"] >= args.min_support]
    if not cands:
        print("没有可蒸馏的候选：先跑几次 AI 生成，攒下引擎通过的段再回来。")
        return 0
    _write_proposed(cands, pathlib.Path(args.out))
    print("%-28s %-6s %-8s %s" % ("候选", "支持", "段", "形态标记"))
    for c in cands:
        print("%-28s %-6d %-8s %s"
              % (c["id"][:28], c["evidence"]["support"], c["steps"][0], c["markers"][0]))
    print("\n写到 %s（status: proposed，人工审后移入 lessons.json 才生效）" % args.out)
    skipped = getattr(distill, "last_skipped", 0)
    if skipped:
        print("另有 %d 条通过规则**定不出形态标记**（大纲里找不到对应 class），未产出候选。" % skipped)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
