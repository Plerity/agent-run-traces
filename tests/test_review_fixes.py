"""Behaviours an independent review found missing or wrong, and the checks that the diagnosis sees only the trace."""

from __future__ import annotations

import builtins
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from agent_run_traces import conventions as C
from agent_run_traces.analysis.report import build_report
from agent_run_traces.analysis.schema import check_coverage
from agent_run_traces.analysis.store import NoSpansError, SpanStore
from agent_run_traces.cli import main
from agent_run_traces.tracing import OtlpJsonFileExporter, new_provider
from agent_run_traces.viewer import render_svg

ROOT = Path(__file__).resolve().parents[1]
HELDOUT = ROOT / "results" / "heldout"
README = (ROOT / "README.md").read_text(encoding="utf-8")


def _export(tmp_path, build, name="spans.jsonl"):
    """Run `build(inst, tracer)` with a file exporter and return the file path."""
    from agent_run_traces.clock import VirtualClock
    from agent_run_traces.instrument import Instrumentor

    path = tmp_path / name
    provider = new_provider(exporter=OtlpJsonFileExporter(path), batch=False)
    tracer = provider.get_tracer("t")
    inst = Instrumentor(tracer, clock=VirtualClock(1_800_000_000_000_000_000), agent_name="a")
    build(inst, tracer)
    provider.shutdown()
    return path


def _one_run(inst):
    @inst.tool("lookup", size_of=lambda a: 10)
    def lookup(q: str):
        return "r"

    with inst.run(task_type="demo", run_id="r1") as run:
        with inst.model_call(model="m", provider="p", messages=[{"role": "user", "content": "x"}]) as call:
            call.first_chunk()
            call.finish(input_tokens=5, output_tokens=2, finish_reason="stop", output="y")
        lookup("a")
        run.set_outcome("success")


# --- a run nested under an application span is still a run (F2) --------------------------------


def test_a_run_under_an_application_span_still_counts_as_a_run(tmp_path):
    flat = _export(tmp_path, lambda inst, tracer: _one_run(inst), "flat.jsonl")

    def nested(inst, tracer):
        with tracer.start_as_current_span("POST /jobs"):
            _one_run(inst)

    wrapped = _export(tmp_path, nested, "nested.jsonl")
    a, b = SpanStore(flat), SpanStore(wrapped)
    assert a.counts()["runs"] == 1 and b.counts()["runs"] == 1
    rows = b.query("tokens_by_task")
    assert [(r["task_type"], r["total_tokens"]) for r in rows] == [("demo", 7)]
    cov = check_coverage(b)
    assert cov["unrecognised"] == 1 and cov["coverage"] == 1.0, "an application span must not count against coverage"


# --- the tool call id (F5) --------------------------------------------------------------------


def test_a_locally_made_call_id_is_not_exported_as_the_conventional_one(traced):
    inst = traced.inst

    @inst.tool("t")
    def t():
        return 1

    with inst.run(task_type="d"):
        t()
        t(_call_id="call_from_model")
    tools = sorted(traced.by_op("execute_tool"), key=lambda s: s.start_time)
    assert C.TOOL_CALL_ID not in tools[0].attributes
    assert tools[0].attributes[C.TOOL_LOCAL_CALL_ID].startswith("call_")
    assert tools[1].attributes[C.TOOL_CALL_ID] == "call_from_model" and C.TOOL_LOCAL_CALL_ID not in tools[1].attributes


def test_retries_without_a_model_id_share_one_local_id(traced):
    from agent_run_traces.instrument import RetryPolicy, ToolError

    inst = traced.inst
    n = {"c": 0}

    @inst.tool("flaky", retry=RetryPolicy(max_attempts=3, backoff_s=0.0))
    def flaky():
        n["c"] += 1
        if n["c"] < 3:
            raise ToolError("e", retriable=True)
        return 1

    with inst.run(task_type="d"):
        flaky()
    ids = {s.attributes[C.TOOL_LOCAL_CALL_ID] for s in traced.by_op("execute_tool")}
    assert len(ids) == 1


def test_coverage_accepts_either_call_id_and_names_what_is_missing(tmp_path):
    p = _export(tmp_path, lambda inst, tracer: _one_run(inst))
    assert check_coverage(SpanStore(p))["coverage"] == 1.0
    doc = [json.loads(line) for line in p.read_text().splitlines()]
    for d in doc:
        for span in d["resourceSpans"][0]["scopeSpans"][0]["spans"]:
            if span["name"].startswith("execute_tool"):
                span["attributes"] = [a for a in span["attributes"] if a["key"] != C.TOOL_LOCAL_CALL_ID]
    p.write_text("\n".join(json.dumps(d) for d in doc) + "\n")
    cov = check_coverage(SpanStore(p))
    assert cov["coverage"] < 1.0 and cov["violations"][0]["missing"] == [f"{C.TOOL_CALL_ID} or {C.TOOL_LOCAL_CALL_ID}"]


# --- query values are checked (F7) ----------------------------------------------------------------


def test_token_and_retry_queries_give_the_recorded_values():
    store = SpanStore(HELDOUT / "spans")
    tokens = {r["task_type"]: r for r in store.query("tokens_by_task")}
    assert tokens["plan_trip"]["tokens_per_success_all_runs"] == 26328
    assert tokens["process_upload"]["tokens_per_success_all_runs"] == 8104
    assert tokens["process_upload"]["tokens_per_successful_run"] == 6900
    retry = {r["tool"]: r for r in store.query("retry_cost")}
    assert retry["lookup_inventory"]["failed_attempts"] == 49
    assert retry["lookup_inventory"]["retry_cost_s"] == pytest.approx(41.14, abs=0.01)
    assert retry["lookup_inventory"]["pct_of_all_run_time"] == pytest.approx(1.52, abs=0.01)


def test_token_query_on_a_hand_built_trace(tmp_path):
    def build(inst, tracer):
        for i, (tokens_in, outcome) in enumerate([(100, "success"), (300, "success"), (600, "tool_failed")]):
            with inst.run(task_type="t", run_id=f"r{i}") as run:
                with inst.model_call(model="m", provider="p") as call:
                    call.first_chunk()
                    call.finish(input_tokens=tokens_in, output_tokens=0, finish_reason="stop")
                run.set_outcome(outcome)

    rows = SpanStore(_export(tmp_path, build)).query("tokens_by_task")
    assert rows[0]["successful_runs"] == 2 and rows[0]["runs"] == 3
    assert rows[0]["tokens_per_successful_run"] == 200  # (100 + 300) / 2
    assert rows[0]["tokens_per_success_all_runs"] == 500  # 1000 tokens charged to 2 successes
    assert rows[0]["tokens_in_unsuccessful_runs"] == 600


def test_readme_query_table_matches_the_recorded_analysis():
    rep = json.loads((HELDOUT / "analysis.json").read_text())
    tokens = {r["task_type"]: r for r in rep["tokens_by_task"]}
    retry = {r["tool"]: r for r in rep["retry_cost"]}
    for value in (f"{tokens['plan_trip']['tokens_per_success_all_runs']:,.0f}", f"{tokens['process_upload']['tokens_per_success_all_runs']:,.0f}",
                  f"{tokens['process_upload']['tokens_per_successful_run']:,.0f}"):
        assert value in README, value
    assert f"{retry['lookup_inventory']['failed_attempts']} failed attempts, {retry['lookup_inventory']['retry_cost_s']:.1f} s" in README
    assert f"{retry['lookup_inventory']['pct_of_all_run_time']:.2f} percent" in README
    ttft = {r["model"]: r for r in rep["ttft_by_model"]}
    for model, row in ttft.items():
        assert f"`{model}` p50 {row['p50_s']:.2f} s ({row['n']} calls)" in README or f"`{model}` {row['p50_s']:.2f} s ({row['n']})" in README


def test_analysis_of_the_shipped_spans_gives_the_shipped_findings():
    shipped = json.loads((HELDOUT / "blind_check.json").read_text())["analysis_findings"]
    assert build_report(HELDOUT / "spans")["findings"] == shipped


# --- the diagnosis sees only the trace (the strip test) ---------------------------------------------


def _strip(src: Path, dst: Path) -> None:
    """Rewrite the held-out spans keeping only what a trace carries: no file name, no resource
    attributes, no scope name, run ids replaced by opaque tokens, no run id in the span names."""
    ids: dict[str, str] = {}
    out = []
    with gzip.open(src, "rt") as fh:
        for line in fh:
            doc = json.loads(line)
            for rs in doc["resourceSpans"]:
                rs["resource"] = {"attributes": [{"key": "service.name", "value": {"stringValue": "x"}}]}
                for ss in rs["scopeSpans"]:
                    ss["scope"] = {"name": "x"}
                    for span in ss["spans"]:
                        for a in span["attributes"]:
                            if a["key"] == C.RUN_ID:
                                token = ids.setdefault(a["value"]["stringValue"], f"opaque-{len(ids):05d}")
                                a["value"]["stringValue"] = token
            out.append(json.dumps(doc))
    dst.write_text("\n".join(out) + "\n")


def test_diagnosis_is_unchanged_when_labels_and_file_names_are_stripped(tmp_path):
    shipped = build_report(HELDOUT / "spans")
    stripped_dir = tmp_path / "zz" / "nothing_to_see"
    stripped_dir.mkdir(parents=True)
    stripped = stripped_dir / "q7.jsonl"
    _strip(HELDOUT / "spans" / "spans.jsonl.gz", stripped)
    text = stripped.read_text()
    for word in ("heldout", "synthetic-agent-service", "replay"):
        assert word not in text, word
    other = build_report(stripped)
    def without_run_ids(findings):  # the only place a run id is echoed back is a list of examples
        out = []
        for f in findings:
            ev = dict(f["evidence"])
            n = len(ev.pop("example_runs", []))
            out.append({**f, "evidence": ev, "examples": n})
        return out

    assert without_run_ids(other["findings"]) == without_run_ids(shipped["findings"])
    assert len(shipped["findings"]) == 4
    for key in ("tool_latency", "tool_latency_by_size", "tool_failures", "ttft_by_model", "retry_cost", "tokens_by_task"):
        assert other[key] == shipped[key], key


def test_diagnosis_opens_no_file_but_the_span_file_and_its_own_package_through_open_and_read_text(tmp_path):
    # This spy sees reads made through builtins.open and Path.read_text only. A read through io.open,
    # os.open, Path.read_bytes or DuckDB itself would not show here; the strip test above, the import and
    # source tests in test_workload_and_analysis.py, and a system-call trace are the other evidence.
    stripped = tmp_path / "only.jsonl"
    _strip(HELDOUT / "spans" / "spans.jsonl.gz", stripped)
    import agent_run_traces.analysis as analysis_pkg

    package = Path(analysis_pkg.__file__).parent.resolve()
    seen: list[Path] = []
    real_open = builtins.open
    real_read_text = Path.read_text

    def spy_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)):
            seen.append(Path(file).resolve())
        return real_open(file, *args, **kwargs)

    def spy_read_text(self, *args, **kwargs):
        seen.append(self.resolve())
        return real_read_text(self, *args, **kwargs)

    with mock.patch.object(builtins, "open", spy_open), mock.patch.object(Path, "read_text", spy_read_text):
        build_report(stripped)
    assert seen, "the spy saw nothing, so it proves nothing"
    in_package = [p for p in seen if package in p.parents]
    assert in_package, "the SQL files should have been read through the spy"
    stray = [p for p in seen if package not in p.parents and p != stripped.resolve() and "site-packages" not in str(p)
             and not str(p).startswith(("/usr/", "/lib/", "/proc/", "/sys/", "/etc/"))]
    assert stray == [], stray
    assert not [p for p in seen if "truth" in p.name or p.parent.name == "workload" or p.name.startswith("scripts")]


# --- loud failures (F8, F9, F12, N10) --------------------------------------------------------------


def test_empty_and_foreign_input_is_an_error_not_a_clean_bill_of_health(tmp_path, capsys):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    foreign = tmp_path / "foreign.jsonl"
    foreign.write_text('{"hello": "world"}\n')
    for bad in (empty, foreign):
        with pytest.raises(NoSpansError):
            SpanStore(bad)
        assert main(["analyze", "--spans", str(bad)]) == 2
    assert main(["analyze", "--spans", str(HELDOUT / "workload")]) == 2  # the recorded scripts, a plausible slip
    err = capsys.readouterr().err
    assert err.count("error:") == 3


def test_spans_without_any_run_are_an_error(tmp_path, capsys):
    p = _export(tmp_path, lambda inst, tracer: tracer.start_span("just a span").end())
    assert main(["analyze", "--spans", str(p)]) == 2
    assert "no agent run" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["analyze", "--spans", "/nonexistent/spans"],
    ["tree", "--spans", "{spans}", "--run", "run-9999"],
    ["blind-check", "--spans", "{spans}", "--truth", "/nonexistent/truth.json"],
    ["sweep", "--seeds", ""],
    ["sweep", "--seeds", "5-3"],
    ["sweep", "--seeds", "abc"],
])
def test_bad_input_gives_a_message_and_status_2(argv, capsys):
    argv = [a.replace("{spans}", str(HELDOUT / "spans")) for a in argv]
    assert main(argv) == 2
    assert capsys.readouterr().err.startswith("error:")


def test_score_with_a_file_of_the_wrong_shape(tmp_path, capsys):
    f = tmp_path / "f.json"
    f.write_text("{}")
    assert main(["score", "--findings", str(f), "--truth", str(HELDOUT / "truth" / "ground_truth.json")]) == 2
    assert "error:" in capsys.readouterr().err


def test_check_schema_exits_1_on_an_incomplete_span(tmp_path):
    p = tmp_path / "spans.jsonl"
    shutil.copy(HELDOUT / "spans" / "spans.jsonl.gz", tmp_path / "s.gz")
    with gzip.open(tmp_path / "s.gz", "rt") as fh:
        docs = [json.loads(line) for line in fh]
    first = docs[0]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    victim = next(s for s in first if s["name"].startswith("execute_tool"))
    victim["attributes"] = [a for a in victim["attributes"] if a["key"] != C.ARGS_DIGEST]
    p.write_text("\n".join(json.dumps(d) for d in docs) + "\n")
    assert main(["check-schema", "--spans", str(p)]) == 1


def test_missing_duckdb_gives_an_install_hint(tmp_path):
    code = (
        "import sys; sys.modules['duckdb'] = None\n"
        "try:\n"
        "    import agent_run_traces.analysis.store\n"
        "except ImportError as e:\n"
        "    print(e); sys.exit(0)\n"
        "sys.exit(3)\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    assert res.returncode == 0 and "agent-run-traces[analysis]" in res.stdout, res.stderr


def test_the_svg_waterfall_handles_a_run_longer_than_twenty_minutes():
    row = {"span_id": "a", "parent_span_id": None, "name": "invoke_agent x", "op": "invoke_agent", "start_ns": 0,
           "end_ns": int(5000 * 1e9), "duration_s": 5000.0, "status": "UNSET", "attrs": {}}
    svg = render_svg([row], "long")
    assert svg.startswith("<svg") and "5000" not in svg.split("<text")[0]


# --- the second review: the OpenAI-compatible adapter, several runs in a trace, bad span files ---------


def test_a_made_up_tool_id_from_the_openai_adapter_is_not_exported_as_the_conventional_one(traced):
    from types import SimpleNamespace as NS

    from agent_run_traces.adapters.openai_compat import OpenAICompatModel
    from agent_run_traces.agent import Task, run_agent
    from test_adapters import TOOLS, _chunk, _openai_client, _tc

    inst = traced.inst
    client, _ = _openai_client(traced.clock, [
        [(0.1, _chunk(tool_calls=[_tc(0, None, "lookup", '{"q": "x"}')])), (0.0, _chunk(finish="tool_calls")),
         (0.0, _chunk(choices=False, usage=NS(prompt_tokens=4, completion_tokens=2)))],
        [(0.1, _chunk(content="done", finish="stop")), (0.0, _chunk(choices=False, usage=NS(prompt_tokens=6, completion_tokens=1)))],
    ])

    @inst.tool("lookup")
    def lookup(q: str):
        return "r"

    model = OpenAICompatModel(inst, client, "local-test")
    assert run_agent(inst, model, {"lookup": lookup}, Task("r", "demo", "go"), tool_defs=TOOLS) == "success"
    tool = traced.by_op("execute_tool")[0]
    assert C.TOOL_CALL_ID not in tool.attributes, "a server sent no id; the made-up one must not be exported as conventional"
    assert tool.attributes[C.TOOL_LOCAL_CALL_ID].startswith("call_")


def _app_span_with_runs(inst, tracer, n_runs, task="batch"):
    with tracer.start_as_current_span("POST /batch"):
        for i in range(n_runs):
            with inst.run(task_type=task, run_id=f"b{i}") as run:
                with inst.tool_call("config", {"k": "settings"}):
                    pass
                run.set_outcome("success")


def test_a_trace_holding_many_runs_is_not_analysed_and_gives_no_false_loop(tmp_path):
    def build(inst, tracer):
        _app_span_with_runs(inst, tracer, 30)
        for i in range(3):
            with inst.run(task_type="plain", run_id=f"p{i}") as run:
                run.set_outcome("success")

    path = _export(tmp_path, build)
    rep = build_report(path)
    assert [(r["runs"], r["status"]) for r in rep["not_analysed"]] == [(30, "more than one run in this trace: not analysed")]
    assert rep["counts"]["runs"] == 3
    assert [f for f in rep["findings"] if f["kind"] == "tool_loop"] == []
    assert main(["analyze", "--spans", str(path), "--out", str(tmp_path / "r.json")]) == 0


def test_only_many_run_traces_is_an_error_that_says_so(tmp_path, capsys):
    path = _export(tmp_path, lambda inst, tracer: _app_span_with_runs(inst, tracer, 5))
    assert main(["analyze", "--spans", str(path)]) == 2
    assert "more than one run each and are not analysed" in capsys.readouterr().err


def test_a_loop_of_calls_with_no_model_ids_is_still_found(tmp_path):
    def build(inst, tracer):
        @inst.tool("poll")
        def poll(q: str):
            return "same"

        for i in range(4):  # four runs that each call the tool four times with the same arguments, no ids supplied
            with inst.run(task_type="loopy", run_id=f"l{i}") as run:
                for _ in range(4):
                    poll("x")
                run.set_outcome("success")
        for i in range(8):
            with inst.run(task_type="quiet", run_id=f"q{i}") as run:
                poll(f"y{i}")
                run.set_outcome("success")

    rep = build_report(_export(tmp_path, build))
    assert [(f["kind"], f["subject"]) for f in rep["findings"] if f["kind"] == "tool_loop"] == [("tool_loop", "loopy")]


def test_a_run_without_a_given_id_still_counts_as_a_run(tmp_path):
    def build(inst, tracer):
        for _ in range(3):
            with inst.run(task_type="t") as run:
                run.set_outcome("success")

    store = SpanStore(_export(tmp_path, build))
    ids = [r[0] for r in store.con.execute("SELECT run_id FROM runs").fetchall()]
    assert len(ids) == 3 and len(set(ids)) == 3


def test_the_same_file_named_twice_is_read_once():
    spans = HELDOUT / "spans"
    once = SpanStore(spans).counts()
    twice = SpanStore([spans, spans / "spans.jsonl.gz"]).counts()
    assert once == twice == {"spans": 3255, "traces": 200, "runs": 200}


def _valid_lines():
    with gzip.open(HELDOUT / "spans" / "spans.jsonl.gz", "rt") as fh:
        return fh.read().splitlines()


@pytest.mark.parametrize("kind", [
    "truncated_gzip", "bad_line", "binary", "bad_timestamp", "wrong_type", "cut_last_line", "no_match",
])
@pytest.mark.parametrize("command", ["analyze", "check-schema", "tree"])
def test_corrupt_or_unmatched_span_input_is_a_one_line_error_with_status_2(tmp_path, capsys, kind, command):
    good = _valid_lines()
    p = tmp_path / "in.jsonl"
    spans: str = str(p)
    if kind == "truncated_gzip":
        raw = (HELDOUT / "spans" / "spans.jsonl.gz").read_bytes()
        p = tmp_path / "in.jsonl.gz"
        p.write_bytes(raw[: len(raw) // 2])
        spans = str(p)
    elif kind == "bad_line":
        p.write_text(good[0] + "\n{not json\n")
    elif kind == "binary":
        p.write_bytes(os.urandom(2048))
    elif kind == "bad_timestamp":
        p.write_text(good[0].replace('"startTimeUnixNano":"', '"startTimeUnixNano":"x', 1) + "\n")
    elif kind == "wrong_type":
        p.write_text("[1, 2, 3]\n")
    elif kind == "cut_last_line":
        p.write_text(good[0] + "\n" + good[1][: len(good[1]) // 2])
    else:
        spans = str(tmp_path / "nothing_here_*.jsonl")
    argv = [command, "--spans", spans] + (["--run", "run-0000"] if command == "tree" else [])
    assert main(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and len(err.strip().splitlines()) == 1, err


def test_generate_and_sweep_refuse_zero_runs(tmp_path, capsys):
    assert main(["generate", "--seed", "1", "--runs", "0", "--workload-dir", str(tmp_path / "w"), "--truth-dir", str(tmp_path / "t")]) == 2
    assert main(["sweep", "--seeds", "1", "--runs", "0"]) == 2
    assert capsys.readouterr().err.count("--runs must be at least 1") == 2


# --- the recorded detector results are pinned (S6) ---------------------------------------------------


def test_the_recorded_sweep_rows_are_reproduced_by_the_current_detectors():
    """Regenerates six sweep seeds (misses of each kind, and seeds that sit next to a threshold: 115, 127 and 132) and
    requires the rows to equal the recorded sweep. A changed threshold or detector that moves a figure fails here."""
    from agent_run_traces.sweep import run_sweep

    recorded = {r["seed"]: r for r in json.loads((ROOT / "results" / "sweep_seeds_100_139.json").read_text())["per_seed"]}
    fresh = run_sweep([100, 105, 106, 115, 127, 132], 100)
    for row in fresh["per_seed"]:
        assert row == recorded[row["seed"]], row["seed"]
    assert any(r["missed"] for r in fresh["per_seed"]), "the pinned seeds should include a miss, or they pin little"


def test_the_recorded_held_out_score_is_reproduced_from_the_recorded_spans():
    from agent_run_traces.scoring import load_truth, score_findings

    recorded = json.loads((HELDOUT / "blind_check.json").read_text())
    findings = build_report(HELDOUT / "spans")["findings"]
    assert score_findings(findings, load_truth(HELDOUT / "truth" / "ground_truth.json")) == recorded["score"]
