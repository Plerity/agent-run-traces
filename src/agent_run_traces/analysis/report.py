"""The analysis: run every query and the detectors over a set of span files."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .detect import propose_faults
from .store import NoSpansError, SpanStore

QUERIES = (
    "tool_latency", "tool_latency_by_size", "tokens_by_task", "run_repeats", "tool_failures", "retry_cost",
    "ttft_by_model",
)


def build_report(paths: str | Path | Sequence[str | Path]) -> dict[str, Any]:
    store = SpanStore(paths)
    report: dict[str, Any] = {"counts": store.counts()}
    skipped = store.multi_run_traces()
    if report["counts"]["runs"] == 0:
        why = (f"; {len(skipped)} trace(s) hold more than one run each and are not analysed" if skipped else "")
        raise NoSpansError(f"the spans hold no agent run (an invoke_agent span carrying agent_run.run.id){why}")
    for name in QUERIES:
        rows = store.query(name)
        if name == "run_repeats":
            rows = [r for r in rows if r["max_repeat"] >= 3 or r["repeat_blocks"]]
        report[name] = rows
    report["findings"] = [f.as_dict() for f in propose_faults(store)]
    if skipped:  # absent when empty, so a report of ordinary one-run traces is unchanged
        report["not_analysed"] = skipped
    return report
