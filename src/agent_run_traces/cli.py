"""Command line: `agent-run-traces <command>`.

Commands that need only DuckDB (analyze, check-schema, tree, waterfall) import
nothing from OpenTelemetry.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _dump(obj: Any, path: str | None) -> None:
    text = json.dumps(obj, indent=2, sort_keys=True) + "\n"
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def cmd_generate(a: argparse.Namespace) -> int:
    from .workload.generate import generate, write_workload

    if a.runs < 1:
        raise ValueError("--runs must be at least 1")
    wl = generate(a.seed, a.runs)
    scripts, truth = write_workload(wl, a.workload_dir, a.truth_dir)
    print(f"wrote {len(wl.scripts)} recorded runs to {scripts}")
    print(f"wrote the ground truth to {truth} (keep it out of the directory you analyse)")
    return 0


def cmd_replay(a: argparse.Namespace) -> int:
    from .workload.generate import read_scripts
    from .workload.runner import replay_scripts

    scripts = read_scripts(Path(a.workload_dir) / "scripts.jsonl")
    if a.limit:
        scripts = scripts[: a.limit]
    exporter: Any = None
    if a.otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=a.otlp_endpoint)
    elif a.spans_out:
        from .tracing import OtlpJsonFileExporter

        out = Path(a.spans_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        exporter = OtlpJsonFileExporter(out)
    stats = replay_scripts(scripts, exporter, instrument=not a.no_instrument, id_seed=a.id_seed, capture_content=a.capture_content)
    print(f"replayed {stats.runs} runs in {stats.wall_s:.2f}s: {stats.outcomes}")
    return 0


def cmd_analyze(a: argparse.Namespace) -> int:
    from .analysis.report import build_report

    report = build_report(a.spans)
    _dump(report, a.out)
    if a.out:
        print(f"{report['counts']['runs']} runs, {report['counts']['spans']} spans; {len(report['findings'])} findings -> {a.out}")
        for f in report["findings"]:
            print(f"  [{f['kind']}] {f['summary']}")
        if report.get("not_analysed"):
            print(f"  {len(report['not_analysed'])} trace(s) hold more than one run: not analysed at run level")
    return 0


def cmd_score(a: argparse.Namespace) -> int:
    from .scoring import load_truth, score_findings

    findings = json.loads(Path(a.findings).read_text(encoding="utf-8"))["findings"]
    result = score_findings(findings, load_truth(a.truth))
    _dump(result, a.out)
    if a.out:
        print(f"found {result['found']}/{result['faults_injected']}, missed {result['missed']}, false alarms {result['false_alarms']}")
    return 0


def cmd_blind_check(a: argparse.Namespace) -> int:
    from .analysis.report import build_report
    from .scoring import load_truth, score_findings

    report = build_report(a.spans)  # the analysis is handed the span files only
    result = score_findings(report["findings"], load_truth(a.truth))  # then the truth is opened
    _dump({"analysis_findings": report["findings"], "score": result}, a.out)
    print(f"found {result['found']}/{result['faults_injected']}, missed {result['missed']}, false alarms {result['false_alarms']}")
    return 0


def cmd_check_schema(a: argparse.Namespace) -> int:
    from .analysis.schema import check_coverage
    from .analysis.store import SpanStore

    cov = check_coverage(SpanStore(a.spans))
    _dump(cov, a.out)
    extra = f"; {cov['unrecognised']} application spans not judged" if cov["unrecognised"] else ""
    print(f"{cov['complete']}/{cov['spans']} spans carry every required attribute ({cov['coverage']:.1%}){extra}")
    return 0 if cov["spans"] and cov["complete"] == cov["spans"] else 1


def cmd_tree(a: argparse.Namespace) -> int:
    from .viewer import render_tree_for

    print(render_tree_for(a.spans, a.run))
    return 0


def cmd_waterfall(a: argparse.Namespace) -> int:
    from .viewer import render_svg_for

    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(render_svg_for(a.spans, a.run), encoding="utf-8")
    print(f"wrote {a.out}")
    return 0


def cmd_overhead(a: argparse.Namespace) -> int:
    from .overhead import run_overhead

    result = run_overhead(a.workload_dir, reps=a.reps, otlp_endpoint=a.otlp_endpoint, runs=a.runs)
    _dump(result, a.out)
    return 0


def cmd_sweep(a: argparse.Namespace) -> int:
    from .sweep import parse_seeds, run_sweep

    result = run_sweep(parse_seeds(a.seeds), a.runs)
    _dump(result, a.out)
    print(f"{len(result['seeds'])} seeds: found {result['found']}/{result['faults_injected']}, missed {result['missed']}, false alarms {result['false_alarms']}; missed by kind {result['missed_by_kind']}")
    return 0


def cmd_demo(a: argparse.Namespace) -> int:
    from .demo import run_demo

    return run_demo(replay=a.replay, pace=a.pace, seed=a.seed, runs=a.runs)


def cmd_live(a: argparse.Namespace) -> int:
    from .live import run_live

    return run_live(a)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agent-run-traces", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("generate", help="write a seeded workload (recorded scripts) and its ground truth, to separate directories")
    g.add_argument("--seed", type=int, required=True)
    g.add_argument("--runs", type=int, default=200)
    g.add_argument("--workload-dir", required=True)
    g.add_argument("--truth-dir", required=True)
    g.set_defaults(fn=cmd_generate)

    r = sub.add_parser("replay", help="replay recorded scripts through the instrumented loop (no model)")
    r.add_argument("--workload-dir", required=True)
    r.add_argument("--spans-out", help="write OTLP/JSON lines to this file")
    r.add_argument("--otlp-endpoint", help="send OTLP/HTTP spans here (for example a local Collector's /v1/traces)")
    r.add_argument("--id-seed", type=int, default=1)
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--no-instrument", action="store_true")
    r.add_argument("--capture-content", action="store_true", help="record opt-in content attributes (off by default)")
    r.set_defaults(fn=cmd_replay)

    an = sub.add_parser("analyze", help="run the queries and propose faults from span files alone (DuckDB only)")
    an.add_argument("--spans", nargs="+", required=True, help="directory, file or glob of *.jsonl / *.jsonl.gz")
    an.add_argument("--out")
    an.set_defaults(fn=cmd_analyze)

    sc = sub.add_parser("score", help="score a findings file against a ground-truth file")
    sc.add_argument("--findings", required=True)
    sc.add_argument("--truth", required=True)
    sc.add_argument("--out")
    sc.set_defaults(fn=cmd_score)

    bc = sub.add_parser("blind-check", help="analyze the spans, then score the proposed faults against the ground truth")
    bc.add_argument("--spans", nargs="+", required=True)
    bc.add_argument("--truth", required=True)
    bc.add_argument("--out")
    bc.set_defaults(fn=cmd_blind_check)

    cs = sub.add_parser("check-schema", help="attribute coverage of exported spans (exit 1 if any span is incomplete)")
    cs.add_argument("--spans", nargs="+", required=True)
    cs.add_argument("--out")
    cs.set_defaults(fn=cmd_check_schema)

    t = sub.add_parser("tree", help="print one run as an indented span tree with durations")
    t.add_argument("--spans", nargs="+", required=True)
    t.add_argument("--run", required=True, help="run id, for example run-0007")
    t.set_defaults(fn=cmd_tree)

    w = sub.add_parser("waterfall", help="render one run as an SVG waterfall")
    w.add_argument("--spans", nargs="+", required=True)
    w.add_argument("--run", required=True)
    w.add_argument("--out", required=True)
    w.set_defaults(fn=cmd_waterfall)

    o = sub.add_parser("overhead", help="the same workload with instrumentation off and on")
    o.add_argument("--workload-dir", required=True)
    o.add_argument("--reps", type=int, default=7)
    o.add_argument("--runs", type=int, default=0)
    o.add_argument("--otlp-endpoint", help="also time an export to this OTLP/HTTP endpoint")
    o.add_argument("--out")
    o.set_defaults(fn=cmd_overhead)

    sw = sub.add_parser("sweep", help="the blind check over many seeds (generate, replay, analyse, score)")
    sw.add_argument("--seeds", required=True, help="for example 100-119 or 11,12,15")
    sw.add_argument("--runs", type=int, default=100)
    sw.add_argument("--out")
    sw.set_defaults(fn=cmd_sweep)

    d = sub.add_parser("demo", help="a short end-to-end run for a screen recording")
    d.add_argument("--replay", action="store_true", help="required: the demo never calls a model")
    d.add_argument("--pace", type=float, default=0.0, help="seconds to pause between sections")
    d.add_argument("--seed", type=int, default=2026)
    d.add_argument("--runs", type=int, default=200)
    d.set_defaults(fn=cmd_demo)

    lv = sub.add_parser("live", help="run a small subset against a real model and export the spans")
    lv.add_argument("--provider", choices=["anthropic", "openai-compat"], required=True)
    lv.add_argument("--model", required=True)
    lv.add_argument("--base-url", help="for openai-compat, for example http://localhost:11434/v1")
    lv.add_argument("--provider-name", help="gen_ai.provider.name to record for openai-compat (for example ollama)")
    lv.add_argument("--runs", type=int, default=20)
    lv.add_argument("--seed", type=int, default=7)
    lv.add_argument("--max-tokens", type=int, default=1024)
    lv.add_argument("--spans-out")
    lv.add_argument("--otlp-endpoint")
    lv.add_argument("--out", help="write a summary JSON here")
    lv.set_defaults(fn=cmd_live)
    return p


def _is_database_error(exc: BaseException) -> bool:
    """True for DuckDB's own errors, without importing DuckDB when it is not installed."""
    duckdb = sys.modules.get("duckdb")
    return bool(duckdb) and isinstance(exc, duckdb.Error)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "demo" and not args.replay:
        print("demo only runs with --replay (it never calls a model or a service)", file=sys.stderr)
        return 2
    try:
        return int(args.fn(args))
    except (OSError, ValueError, ImportError) as exc:  # missing file, empty input, bad seed list, missing extra
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyError as exc:  # an unknown run id, or a findings or truth file of the wrong shape
        print(f"error: not found or malformed input: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        if not _is_database_error(exc):
            raise
        first = (str(exc).strip().splitlines() or [type(exc).__name__])[0]  # corrupt, truncated or unmatched span input
        print(f"error: the database engine could not read the span input: {first}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
