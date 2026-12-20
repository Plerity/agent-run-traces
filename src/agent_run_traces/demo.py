"""`agent-run-traces demo --replay`: generate, replay, analyse and score, in a few seconds.

Nothing here calls a model or a service. The ground truth is written to a
different directory from the spans and is opened only at the last step, by the
scoring code.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .analysis.report import build_report
from .analysis.store import SpanStore
from .scoring import load_truth, score_findings
from .viewer import load_run, render_tree
from .workload.generate import generate, read_scripts, write_workload
from .workload.runner import replay_scripts


def _table(rows: Sequence[dict[str, Any]], cols: Sequence[tuple[str, str, int]]) -> str:
    head = "  ".join(f"{title:<{w}}" for _, title, w in cols)
    lines = [head, "  ".join("-" * w for _, _, w in cols)]
    for r in rows:
        lines.append("  ".join(f"{str(r[k]):<{w}}" for k, _, w in cols))
    return "\n".join(lines)


def run_demo(*, replay: bool, pace: float, seed: int, runs: int) -> int:
    def pause() -> None:
        if pace:
            time.sleep(pace)

    with tempfile.TemporaryDirectory(prefix="agent-run-traces-demo-") as tmp:
        root = Path(tmp)
        wl = generate(seed, runs)
        write_workload(wl, root / "workload", root / "truth")  # the truth goes to its own directory
        from .tracing import OtlpJsonFileExporter

        spans_file = root / "spans" / "spans.jsonl"
        stats = replay_scripts(read_scripts(root / "workload" / "scripts.jsonl"), OtlpJsonFileExporter(spans_file), instrument=True)
        store = SpanStore(root / "spans")
        counts = store.counts()
        print(f"agent-run-traces demo: replaying a recorded workload (seed {seed}), no model, no service")
        print(f"{stats.runs} agent runs -> {counts['spans']} spans in {counts['traces']} traces, exported as OTLP/JSON\n")
        pause()

        longest = store.con.execute(
            "SELECT r.run_id FROM spans s JOIN runs r USING (trace_id) WHERE s.op = 'execute_tool' "
            "ORDER BY s.duration_s DESC LIMIT 1"
        ).fetchone()[0]
        print(f"1. One run ({longest}) as a span tree; the bars are a waterfall on the run's own timeline\n")
        print(render_tree(load_run(store, longest)))
        print()
        pause()

        report = build_report(root / "spans")
        print("2. Which tool is slowest at p95, and for which inputs?\n")
        print(_table(report["tool_latency"], [("tool", "tool", 18), ("n", "calls", 6), ("p50_s", "p50 s", 7), ("p95_s", "p95 s", 7)]))
        slowest = report["tool_latency"][0]["tool"]
        print(f"\n   {slowest} by input size:\n")
        rows = [r for r in report["tool_latency_by_size"] if r["tool"] == slowest and r["bucket"] <= 4]
        print(_table(rows, [("size_bucket", "input size", 16), ("n", "calls", 6), ("p50_s", "p50 s", 7), ("p95_s", "p95 s", 7)]))
        print()
        pause()

        print("3. Blind check: faults proposed from the spans alone, then scored against the ground-truth file\n")
        for f in report["findings"]:
            print(f"   proposed  {f['kind']:<22} {f['subject']}")
        score = score_findings(report["findings"], load_truth(root / "truth" / "ground_truth.json"))
        print(f"\n   injected {score['faults_injected']}  found {score['found']}  missed {score['missed']}  false alarms {score['false_alarms']}")
        for m in score["missed_detail"]:
            print(f"   missed    {m['kind']:<22} {m['subject']}  ({m['affected_runs']} runs touched)")
    return 0
