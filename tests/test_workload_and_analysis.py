from __future__ import annotations

import ast
import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_run_traces.analysis.detect import propose_faults
from agent_run_traces.analysis.report import build_report
from agent_run_traces.analysis.schema import check_coverage
from agent_run_traces.analysis.store import SpanStore
from agent_run_traces.scoring import load_truth, score_findings
from agent_run_traces.tracing import OtlpJsonFileExporter
from agent_run_traces.workload.generate import generate, read_scripts
from agent_run_traces.workload.runner import replay_scripts

SRC = Path(__file__).resolve().parents[1] / "src" / "agent_run_traces"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(scope="module")
def replayed(tmp_path_factory):
    root = tmp_path_factory.mktemp("replayed")
    wl = generate(11, 100)
    spans = root / "spans" / "spans.jsonl"
    stats = replay_scripts(wl.scripts, OtlpJsonFileExporter(spans))
    return wl, root / "spans", stats


def test_generator_is_deterministic_and_seed_changes_the_faults():
    a, b, c = generate(11, 30), generate(11, 30), generate(12, 30)
    assert a.scripts == b.scripts and a.truth == b.truth
    assert a.scripts != c.scripts
    subjects = {tuple((f["kind"], f["subject"]) for f in generate(s, 5).truth["faults"]) for s in range(30)}
    assert len(subjects) > 5, "the seed should move the faults around"


def test_scripts_carry_no_fault_labels():
    text = json.dumps(generate(11, 40).scripts)
    for word in ("fault", "truth", "decoy", "slow_large_input", "intermittent_failure", "tool_loop", "slow_ttft"):
        assert word not in text


def test_replay_executes_every_recorded_outcome(replayed):
    wl, _spans, stats = replayed
    assert stats.runs == 100
    expected: dict[str, int] = {}
    for s in wl.scripts:
        expected[s["expected_outcome"]] = expected.get(s["expected_outcome"], 0) + 1
    assert stats.outcomes == expected


def test_replay_is_deterministic(tmp_path):
    wl = generate(13, 25)
    outs = []
    for i in range(2):
        p = tmp_path / f"s{i}.jsonl"
        replay_scripts(wl.scripts, OtlpJsonFileExporter(p), batch=False)
        outs.append(sorted(json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["spanId"] for line in p.read_text().splitlines()))
    assert outs[0] == outs[1]


def test_every_exported_span_carries_every_required_attribute(replayed):
    _wl, spans, _ = replayed
    cov = check_coverage(SpanStore(spans))
    assert cov["spans"] > 1000
    assert cov["complete"] == cov["spans"] and cov["violations"] == []
    assert set(cov["by_kind"]) == {"invoke_agent", "chat", "execute_tool", "guard", "backoff"}


def test_coverage_check_can_fail(tmp_path):
    wl = generate(11, 10)
    p = tmp_path / "spans.jsonl"
    replay_scripts(wl.scripts, OtlpJsonFileExporter(p), batch=False)
    doc = [json.loads(line) for line in p.read_text().splitlines()]
    removed = 0
    for d in doc:
        for span in d["resourceSpans"][0]["scopeSpans"][0]["spans"]:
            if span["name"].startswith("execute_tool") and removed < 3:
                span["attributes"] = [a for a in span["attributes"] if a["key"] != "agent_run.tool.args.digest"]
                removed += 1
    p.write_text("\n".join(json.dumps(d) for d in doc) + "\n")
    cov = check_coverage(SpanStore(p))
    assert cov["complete"] == cov["spans"] - 3
    assert cov["violations"][0]["missing"] == ["agent_run.tool.args.digest"]


def test_blind_check_on_a_development_seed(replayed):
    wl, spans, _ = replayed
    report = build_report(spans)
    score = score_findings(report["findings"], wl.truth)
    assert score["found"] == 4 and score["false_alarms"] == 0


def test_scoring_counts_found_missed_and_false_alarms():
    truth = {
        "faults": [
            {"kind": "slow_ttft", "subject": "m1", "affected_runs": ["a", "b"]},
            {"kind": "tool_loop", "subject": "t1", "affected_runs": []},
        ],
        "decoys": [{"false_alarm_kind": "slow_large_input", "subject": "export"}],
    }
    findings = [
        {"kind": "slow_ttft", "subject": "m1"},
        {"kind": "slow_large_input", "subject": "export"},
        {"kind": "tool_loop", "subject": "wrong"},
    ]
    s = score_findings(findings, truth)
    assert (s["found"], s["missed"], s["false_alarms"]) == (1, 1, 2)
    assert s["missed_detail"] == [{"kind": "tool_loop", "subject": "t1", "affected_runs": 0}]
    detail = {(d["kind"], d["subject"]): d for d in s["false_alarm_detail"]}
    assert detail[("tool_loop", "wrong")]["wrong_subject_for_real_kind"] is True
    assert detail[("slow_large_input", "export")]["is_listed_decoy"] is True


# --- the analysis never sees the ground truth --------------------------------------------------


def _analysis_sources():
    return sorted((SRC / "analysis").glob("*.py"))


def test_analysis_modules_do_not_import_scoring_or_the_workload():
    forbidden = {"scoring", "workload", "demo", "live", "tracing", "instrument"}
    for path in _analysis_sources():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = (node.module or "").split(".")
                names = {a.name for a in node.names}
                hit = (set(mod) | names) & forbidden
                assert not hit, f"{path.name} imports {hit}"
            elif isinstance(node, ast.Import):
                for a in node.names:
                    assert not (set(a.name.split(".")) & forbidden), f"{path.name} imports {a.name}"


def test_analysis_sources_never_name_the_truth_file():
    for path in _analysis_sources():
        text = path.read_text().lower()
        assert "ground_truth" not in text and "truth" not in text, path.name
    for sql in (SRC / "analysis" / "sql").glob("*.sql"):
        assert "truth" not in sql.read_text().lower()


def test_analysis_runs_with_the_truth_file_unreadable(tmp_path):
    wl = generate(11, 40)
    truth_dir, spans_dir = tmp_path / "truth", tmp_path / "spans"
    truth_dir.mkdir()
    truth_file = truth_dir / "ground_truth.json"
    truth_file.write_text(json.dumps(wl.truth))
    replay_scripts(wl.scripts, OtlpJsonFileExporter(spans_dir / "spans.jsonl"))
    truth_file.chmod(0)
    try:
        if os.access(truth_file, os.R_OK):
            pytest.skip("running as a user that can read a mode-000 file")
        report = build_report(spans_dir)
        assert report["counts"]["runs"] == 40
        assert not (spans_dir / "ground_truth.json").exists()
    finally:
        truth_file.chmod(0o600)
        assert load_truth(truth_file)["seed"] == 11  # only the scoring side can open it again


def test_analysis_needs_only_duckdb_not_opentelemetry():
    code = (
        "import sys, agent_run_traces.analysis.report, agent_run_traces.analysis.schema, agent_run_traces.viewer;"
        "bad = [m for m in sys.modules if m.startswith('opentelemetry') or m.startswith('google.protobuf')];"
        "sys.exit(1 if bad else 0)"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(SRC.parent)})
    assert res.returncode == 0, res.stderr


# --- reading what a real Collector wrote -----------------------------------------------------------


def test_loader_reads_collector_file_exporter_output():
    """tests/fixtures/collector_spans.jsonl.gz was written by a real OpenTelemetry Collector (file exporter)
    receiving the first 12 runs of generate(11, 40) over OTLP/HTTP. Enums are integers there."""
    fixture = FIXTURES / "collector_spans.jsonl.gz"
    text = gzip.decompress(fixture.read_bytes()).decode()
    assert '"kind":3' in text and '"code":2' in text, "not Collector-shaped output"
    store = SpanStore(fixture)
    counts = store.counts()
    assert counts["runs"] == 12 and counts["traces"] == 12
    assert check_coverage(store)["coverage"] == 1.0
    expected = generate(11, 40).scripts[:12]
    got = {r[0]: r[1] for r in store.con.execute("SELECT run_id, outcome FROM runs").fetchall()}
    assert got == {s["run_id"]: s["expected_outcome"] for s in expected}


def test_collector_and_library_exports_load_to_the_same_spans(tmp_path):
    wl = generate(11, 40)
    own = tmp_path / "own.jsonl"
    replay_scripts(wl.scripts[:12], OtlpJsonFileExporter(own))
    a = SpanStore(own).con.execute("SELECT span_id, name, kind, status, duration_s FROM spans ORDER BY span_id").fetchall()
    b = SpanStore(FIXTURES / "collector_spans.jsonl.gz").con.execute(
        "SELECT span_id, name, kind, status, duration_s FROM spans ORDER BY span_id"
    ).fetchall()
    assert a == b


def test_findings_are_ordered_by_kind_and_carry_evidence(replayed):
    _wl, spans, _ = replayed
    findings = propose_faults(SpanStore(spans))
    assert [f.kind for f in findings] == ["slow_large_input", "intermittent_failure", "tool_loop", "slow_ttft"]
    assert all(f.evidence for f in findings)


def test_read_scripts_round_trip(tmp_path):
    from agent_run_traces.workload.generate import write_workload

    wl = generate(3, 5)
    scripts, truth = write_workload(wl, tmp_path / "w", tmp_path / "t")
    assert read_scripts(scripts) == wl.scripts
    assert truth.parent != scripts.parent
