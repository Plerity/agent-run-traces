"""Overhead: the same recorded workload with instrumentation off and on.

All latencies in the recorded workload are simulated and not slept, so the loop
does no waiting and no real I/O. The difference between "off" and "on" is
therefore the whole cost of the instrumentation (span objects, attribute hashing,
batching, encoding and, in the last mode, the OTLP/HTTP export), measured
without a model call's seconds on top of it.
"""

from __future__ import annotations

import gzip
import platform
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from .tracing import CountingExporter, OtlpJsonFileExporter
from .workload.generate import read_scripts
from .workload import spec as S
from .workload.runner import replay_scripts


def _simulated_seconds(script: dict[str, Any]) -> float:
    total = sum(s["ttft_s"] + s["decode_s"] for s in script["steps"])
    for t in script["tools"].values():
        total += sum(a["latency_s"] for a in t["attempts"])
        total += sum(S.RETRY_BACKOFF_S * 2**i for i in range(len(t["attempts"]) - 1))
    return total


def _summ(samples: list[float], runs: int) -> dict[str, float]:
    per_run_ms = [s / runs * 1000 for s in samples]
    return {
        "ms_per_run_median": round(statistics.median(per_run_ms), 3),
        "ms_per_run_min": round(min(per_run_ms), 3),
        "ms_per_run_max": round(max(per_run_ms), 3),
    }


def run_overhead(workload_dir: str | Path, *, reps: int = 7, otlp_endpoint: str | None = None, runs: int = 0) -> dict[str, Any]:
    scripts = read_scripts(Path(workload_dir) / "scripts.jsonl")
    if runs:
        scripts = scripts[:runs]
    n = len(scripts)

    def timed(make_exporter: Any, instrument: bool) -> tuple[float, float, Any]:
        exporter = make_exporter() if make_exporter else None
        c0 = time.process_time()
        stats = replay_scripts(scripts, exporter, instrument=instrument)
        return stats.wall_s, time.process_time() - c0, exporter

    # One untimed pass of each mode first (imports, JIT-less warm caches), then `reps` timed passes.
    modes: dict[str, Any] = {
        "off": (None, False),
        "on_encode_only": (lambda: CountingExporter(None), True),
    }
    if otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        modes["on_otlp_http_collector"] = (lambda: OTLPSpanExporter(endpoint=otlp_endpoint), True)

    walls: dict[str, list[float]] = {m: [] for m in modes}
    cpus: dict[str, list[float]] = {m: [] for m in modes}
    counter: CountingExporter | None = None
    for m, (mk, inst) in modes.items():
        timed(mk, inst)
    for _ in range(reps):
        for m, (mk, inst) in modes.items():  # interleaved, so drift hits every mode alike
            w, c, exp = timed(mk, inst)
            walls[m].append(w)
            cpus[m].append(c)
            if m == "on_encode_only":
                counter = exp
    assert counter is not None

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "spans.jsonl"
        replay_scripts(scripts, OtlpJsonFileExporter(path), instrument=True)
        json_bytes = path.stat().st_size
        gz_bytes = len(gzip.compress(path.read_bytes()))

    off = statistics.median(walls["off"])
    result: dict[str, Any] = {
        "runs": n,
        "reps": reps,
        "python": platform.python_version(),
        "spans_per_run": round(counter.spans / n, 2),
        "median_simulated_run_seconds": round(statistics.median(_simulated_seconds(s) for s in scripts), 2),
        "modes": {},
        "exported_bytes_per_run": {
            "otlp_protobuf": round(counter.proto_bytes / n),
            "otlp_json_lines": round(json_bytes / n),
            "otlp_json_lines_gzip": round(gz_bytes / n),
        },
    }
    for m in modes:
        entry = _summ(walls[m], n)
        entry["cpu_ms_per_run_median"] = round(statistics.median(cpus[m]) / n * 1000, 3)
        if m != "off":
            added = (statistics.median(walls[m]) - off) / n * 1000
            entry["added_ms_per_run"] = round(added, 3)
            entry["added_us_per_span"] = round(added * 1000 / result["spans_per_run"], 1)
            entry["added_pct_of_simulated_run"] = round(added / 1000 / result["median_simulated_run_seconds"] * 100, 4)
        result["modes"][m] = entry
    return result
