"""Run the blind check over many seeds: generate, replay, analyse from the spans alone, score."""

from __future__ import annotations

import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from .analysis.report import build_report
from .scoring import score_findings
from .tracing import OtlpJsonFileExporter
from .workload.generate import generate
from .workload.runner import replay_scripts


def parse_seeds(text: str) -> list[int]:
    """`11,12,15-18` -> [11, 12, 15, 16, 17, 18]"""
    seeds: list[int] = []
    for part in text.split(","):
        if "-" in part:
            lo, hi = part.split("-")
            if int(lo) > int(hi):
                raise ValueError(f"empty seed range {part!r}")
            seeds.extend(range(int(lo), int(hi) + 1))
        elif part.strip():
            seeds.append(int(part))
    if not seeds:
        raise ValueError("no seeds given (for example --seeds 100-139)")
    return seeds


def wilson_interval(found: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """95 percent Wilson score interval for a proportion. It treats every injected fault as an independent
    trial, which they are not quite (four share each seed), so read it as a rough width."""
    if total <= 0:
        raise ValueError("no trials")
    p = found / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denom
    return centre - half, centre + half


def run_sweep(seeds: list[int], runs: int) -> dict[str, Any]:
    if runs < 1:
        raise ValueError("--runs must be at least 1")
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="agent-run-traces-sweep-") as tmp:
        for seed in seeds:
            wl = generate(seed, runs)
            spans = Path(tmp) / f"s{seed}" / "spans.jsonl"
            replay_scripts(wl.scripts, OtlpJsonFileExporter(spans))
            findings = build_report(spans.parent)["findings"]  # the analysis is handed the spans only
            score = score_findings(findings, wl.truth)
            rows.append({
                "seed": seed,
                "found": score["found"], "missed": score["missed"], "false_alarms": score["false_alarms"],
                "missed_detail": score["missed_detail"], "false_alarm_detail": score["false_alarm_detail"],
                "fault_runs": {f["kind"]: len(f["affected_runs"]) for f in wl.truth["faults"]},
            })
    injected = 4 * len(rows)
    found = sum(r["found"] for r in rows)
    missed_by_kind: Counter[str] = Counter()
    for r in rows:
        for m in r["missed_detail"]:
            missed_by_kind[m["kind"]] += 1
    return {
        "seeds": seeds, "runs_per_seed": runs, "faults_injected": injected, "found": found,
        "missed": injected - found, "false_alarms": sum(r["false_alarms"] for r in rows),
        "recall": round(found / injected, 3) if injected else None,
        "missed_by_kind": dict(missed_by_kind), "per_seed": rows,
    }
