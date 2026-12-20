"""Propose faults from the exported spans alone.

Four detectors, one per kind of fault the workload can carry. Each reads query
results from `SpanStore` and nothing else: there is no argument, path or import
here that leads to the file listing the injected faults (a test checks that).

The thresholds below were written before any run, were looked at while working on
development seeds 11 to 18, and were not edited afterwards. They were chosen with the
generator's parameters in view, so they fit this workload: `LOOP_MIN_REPEAT` equals the
guard's repeat limit, `TTFT_MIN_MODELS` equals the number of models, and the two
minimum-seconds floors sit just under the smallest fault strengths.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import Any

from .store import SpanStore

# Thresholds (see the module docstring and the README for how they were set).
SLOW_INPUT_MIN_BASE_N = 10  # calls needed in the smallest bucket to have a baseline
SLOW_INPUT_MIN_BUCKET_N = 5
SLOW_INPUT_RATIO = 6.0  # bucket p50 over baseline p50
SLOW_INPUT_MIN_P50_S = 0.75
FAIL_MIN_ATTEMPTS = 30
FAIL_MIN_RATE = 0.10
FAIL_MIN_RECOVERED = 5
LOOP_MIN_REPEAT = 4  # the same tool call with the same arguments, this many times in one run
LOOP_MIN_RUN_SHARE = 0.08
LOOP_MIN_RUNS = 3
TTFT_MIN_N = 20
TTFT_RATIO = 1.5  # model p50 over the median of the models' p50s
TTFT_MIN_P50_S = 0.8
TTFT_MIN_MODELS = 3


@dataclass
class Finding:
    kind: str
    subject: str
    score: float
    summary: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def slow_large_input(store: SpanStore) -> list[Finding]:
    by_tool: dict[str, list[dict[str, Any]]] = {}
    for row in store.query("tool_latency_by_size"):
        by_tool.setdefault(row["tool"], []).append(row)
    out: list[Finding] = []
    for tool, rows in by_tool.items():
        rows.sort(key=lambda r: r["bucket"])
        base = next((r for r in rows if r["n"] >= SLOW_INPUT_MIN_BASE_N), None)
        if base is None or not base["p50_s"]:
            continue
        worst = None
        for r in rows:
            if r["bucket"] <= base["bucket"] or r["n"] < SLOW_INPUT_MIN_BUCKET_N:
                continue
            ratio = r["p50_s"] / base["p50_s"]
            if ratio >= SLOW_INPUT_RATIO and r["p50_s"] >= SLOW_INPUT_MIN_P50_S and (worst is None or ratio > worst[0]):
                worst = (ratio, r)
        if worst:
            ratio, r = worst
            out.append(Finding(
                "slow_large_input", tool, round(ratio, 2),
                f"{tool}: p50 {r['p50_s']}s for inputs {r['size_bucket']} against {base['p50_s']}s for {base['size_bucket']}",
                {"base_bucket": base["size_bucket"], "base_p50_s": base["p50_s"], "slow_bucket": r["size_bucket"],
                 "slow_p50_s": r["p50_s"], "slow_p95_s": r["p95_s"], "n_slow": r["n"], "ratio": round(ratio, 2)},
            ))
    return out


def intermittent_failure(store: SpanStore) -> list[Finding]:
    out: list[Finding] = []
    for r in store.query("tool_failures"):
        if (r["attempts"] >= FAIL_MIN_ATTEMPTS and r["failure_rate"] >= FAIL_MIN_RATE
                and r["retries_that_succeeded"] >= FAIL_MIN_RECOVERED):
            out.append(Finding(
                "intermittent_failure", r["tool"], r["failure_rate"],
                f"{r['tool']}: {r['failed_attempts']} of {r['attempts']} attempts failed ({r['failure_rate']:.0%}, "
                f"mostly {r['common_error']}); {r['retries_that_succeeded']} calls recovered on a retry",
                {k: r[k] for k in ("attempts", "failed_attempts", "failure_rate", "retries_that_succeeded", "common_error")},
            ))
    return out


def tool_loop(store: SpanStore) -> list[Finding]:
    rows = store.query("run_repeats")
    per_task: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        per_task.setdefault(r["task_type"], []).append(r)
    out: list[Finding] = []
    for task, runs in per_task.items():
        looped = [r for r in runs if r["max_repeat"] >= LOOP_MIN_REPEAT or r["repeat_blocks"] > 0]
        share = len(looped) / len(runs)
        if len(looped) >= LOOP_MIN_RUNS and share >= LOOP_MIN_RUN_SHARE:
            versions: dict[str, int] = {}
            for r in looped:
                versions[r["prompt_version"]] = versions.get(r["prompt_version"], 0) + 1
            of_version = {v: sum(1 for r in runs if r["prompt_version"] == v) for v in versions}
            out.append(Finding(
                "tool_loop", task, round(share, 3),
                f"{task}: {len(looped)} of {len(runs)} runs repeated one tool call {LOOP_MIN_REPEAT}+ times "
                f"(prompt versions of the looped runs: {versions}; all runs of those versions: {of_version})",
                {"looped_runs": len(looped), "runs": len(runs), "looped_by_prompt_version": versions,
                 "runs_by_prompt_version": of_version, "repeated_tool": looped[0]["repeated_tool"],
                 "example_runs": [r["run_id"] for r in looped[:5]]},
            ))
    return out


def slow_ttft(store: SpanStore) -> list[Finding]:
    rows = [r for r in store.query("ttft_by_model") if r["n"] >= TTFT_MIN_N]
    if len(rows) < TTFT_MIN_MODELS:
        return []
    ref = statistics.median(r["p50_s"] for r in rows)
    out: list[Finding] = []
    for r in rows:
        ratio = r["p50_s"] / ref if ref else 0.0
        if ratio >= TTFT_RATIO and r["p50_s"] >= TTFT_MIN_P50_S:
            out.append(Finding(
                "slow_ttft", r["model"], round(ratio, 2),
                f"{r['model']}: time to first chunk p50 {r['p50_s']}s, {ratio:.1f}x the median of the models' p50 ({ref:.2f}s)",
                {"p50_s": r["p50_s"], "p95_s": r["p95_s"], "n": r["n"], "reference_p50_s": round(ref, 3)},
            ))
    return out


DETECTORS = (slow_large_input, intermittent_failure, tool_loop, slow_ttft)


def propose_faults(store: SpanStore) -> list[Finding]:
    """Every finding that passes its detector's threshold. Scores are comparable within a
    kind (a ratio or a rate), not across kinds, so the list is ordered by kind, then score."""
    found: list[Finding] = []
    for det in DETECTORS:
        found.extend(sorted(det(store), key=lambda f: -f.score))
    return found
