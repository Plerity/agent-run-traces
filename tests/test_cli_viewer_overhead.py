from __future__ import annotations

import json

import pytest

from agent_run_traces.analysis.store import SpanStore
from agent_run_traces.cli import main
from agent_run_traces.overhead import run_overhead
from agent_run_traces.viewer import load_run, render_svg, render_tree
from agent_run_traces.workload.generate import generate, write_workload
from agent_run_traces.workload.runner import replay_scripts
from agent_run_traces.tracing import OtlpJsonFileExporter


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    root = tmp_path_factory.mktemp("cli")
    wl = generate(11, 60)
    write_workload(wl, root / "workload", root / "truth")
    replay_scripts(wl.scripts, OtlpJsonFileExporter(root / "spans" / "spans.jsonl"))
    return wl, root


def test_cli_end_to_end_blind_check_keeps_the_truth_in_its_own_directory(tree, tmp_path, capsys):
    wl, root = tree
    assert (root / "truth" / "ground_truth.json").exists() and not (root / "spans" / "ground_truth.json").exists()
    out = tmp_path / "blind.json"
    assert main(["blind-check", "--spans", str(root / "spans"), "--truth", str(root / "truth" / "ground_truth.json"), "--out", str(out)]) == 0
    res = json.loads(out.read_text())
    assert set(res) == {"analysis_findings", "score"} and res["score"]["faults_injected"] == 4
    assert "found" in capsys.readouterr().out


def test_cli_analyze_then_score_matches_blind_check(tree, tmp_path):
    _wl, root = tree
    f, s = tmp_path / "f.json", tmp_path / "s.json"
    assert main(["analyze", "--spans", str(root / "spans"), "--out", str(f)]) == 0
    assert main(["score", "--findings", str(f), "--truth", str(root / "truth" / "ground_truth.json"), "--out", str(s)]) == 0
    assert json.loads(s.read_text())["faults_injected"] == 4


def test_cli_check_schema_exit_codes(tree, capsys):
    _wl, root = tree
    assert main(["check-schema", "--spans", str(root / "spans")]) == 0
    assert "100.0%" in capsys.readouterr().out


def test_cli_generate_and_replay_round_trip(tmp_path, capsys):
    w, t, s = tmp_path / "w", tmp_path / "t", tmp_path / "s" / "spans.jsonl"
    assert main(["generate", "--seed", "5", "--runs", "15", "--workload-dir", str(w), "--truth-dir", str(t)]) == 0
    assert main(["replay", "--workload-dir", str(w), "--spans-out", str(s)]) == 0
    assert SpanStore(s).counts()["runs"] == 15
    assert "replayed 15 runs" in capsys.readouterr().out


def test_demo_requires_replay_and_prints_the_three_sections(capsys):
    assert main(["demo"]) == 2
    capsys.readouterr()
    assert main(["demo", "--replay", "--runs", "60", "--seed", "11"]) == 0
    out = capsys.readouterr().out
    assert "1. One run" in out and "2. Which tool is slowest" in out and "3. Blind check" in out
    assert "injected 4" in out and "execute_tool" in out


def test_tree_marks_the_slowest_tool_call_and_svg_is_well_formed(tree):
    _wl, root = tree
    store = SpanStore(root / "spans")
    run_id = store.con.execute(
        "SELECT r.run_id FROM spans s JOIN runs r USING (trace_id) WHERE s.op = 'execute_tool' ORDER BY s.duration_s DESC LIMIT 1"
    ).fetchone()[0]
    rows = load_run(store, run_id)
    text = render_tree(rows)
    assert "slowest tool call" in text and text.splitlines()[0].startswith("invoke_agent")
    svg = render_svg(rows, "t")
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>") and svg.count("<rect") > len(rows)
    with pytest.raises(KeyError):
        load_run(store, "run-9999")


def test_overhead_reports_added_time_and_bytes(tree):
    _wl, root = tree
    res = run_overhead(root / "workload", reps=2, runs=20)
    assert res["runs"] == 20 and res["spans_per_run"] > 5
    assert res["modes"]["off"]["ms_per_run_median"] >= 0
    assert "added_ms_per_run" in res["modes"]["on_encode_only"]
    assert res["exported_bytes_per_run"]["otlp_protobuf"] > 1000
    assert res["exported_bytes_per_run"]["otlp_json_lines_gzip"] < res["exported_bytes_per_run"]["otlp_json_lines"]


def test_demo_output_is_identical_between_runs(capsys):
    outputs = []
    for _ in range(2):
        assert main(["demo", "--replay", "--runs", "40", "--seed", "11"]) == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1] and len(outputs[0].splitlines()) > 20
