"""The README's code runs, and the numbers it prints are the numbers in the results files."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
RESULTS = ROOT / "results"


def _run(path: Path) -> str:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    res = subprocess.run([sys.executable, str(path)], capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
    assert res.returncode == 0, res.stderr
    return res.stdout


def test_readme_example_is_the_example_file_and_prints_what_the_readme_shows(tmp_path):
    blocks = re.findall(r"```python\n(.*?)```\n\n```text\n(.*?)```", README, re.S)
    assert len(blocks) == 1
    code, expected = blocks[0]
    assert code.strip() in (ROOT / "examples" / "basic.py").read_text(encoding="utf-8")
    script = tmp_path / "readme_block.py"
    script.write_text(code, encoding="utf-8")
    assert _run(script).strip() == expected.strip()


def test_example_file_runs():
    assert "execute_tool lookup" in _run(ROOT / "examples" / "basic.py")


def test_readme_blind_check_numbers_match_the_results_files():
    held = json.loads((RESULTS / "heldout" / "blind_check.json").read_text())["score"]
    assert f"{held['found']} of {held['faults_injected']} injected faults found, {held['missed']} missed, {held['false_alarms']} false alarms" in README
    for name, label in (("sweep_seeds_100_139.json", "146 of 160"), ("sweep_dev_seeds_11_18.json", "30 of 32")):
        sweep = json.loads((RESULTS / name).read_text())
        assert f"{sweep['found']} of {sweep['faults_injected']}" == label and label in README
        assert f"{sweep['missed']} missed" in README and sweep["false_alarms"] == 0


def test_readme_overhead_and_coverage_numbers_match_the_results_files():
    ov = json.loads((RESULTS / "heldout" / "overhead.json").read_text())
    cov = json.loads((RESULTS / "heldout" / "schema_coverage.json").read_text())
    assert f"{cov['complete']:,} of {cov['spans']:,}" in README and cov["coverage"] == 1.0
    b = ov["exported_bytes_per_run"]
    for key in ("otlp_protobuf", "otlp_json_lines", "otlp_json_lines_gzip"):
        assert f"{b[key]:,} bytes per run" in README
    assert f"{ov['modes']['off']['ms_per_run_median']:.2f} ms per run off" in README
    assert f"{ov['modes']['on_encode_only']['ms_per_run_median']:.2f} ms per run on" in README
    assert f"{ov['modes']['on_otlp_http_collector']['ms_per_run_median']:.2f} ms per run on with OTLP/HTTP" in README
    assert f"{ov['spans_per_run']:.1f} spans per run" in README
    assert f"{ov['reps']} passes" in README


def test_readme_live_table_matches_the_summaries():
    total_spans = 0
    for d in sorted((RESULTS / "live").iterdir()):
        s = json.loads((d / "summary.json").read_text())
        m = s["per_model"][0]
        assert s["run_date_utc"] == "2026-12-17" and s["attribute_coverage"] == 1.0
        total_spans += s["counts"]["spans"]
        row = next(line for line in README.splitlines() if line.startswith(f"| `{m['model']}`"))
        for value in (f"{m['calls']}", f"{m['input_tokens']:,}", f"{m['output_tokens']:,}", f"{m['ttft_p50_s']:.3f} s", f"{m['call_p50_s']:.3f} s"):
            assert value in row, (m["model"], value)
    assert f"All {total_spans} live spans" in README


def test_results_hold_the_spans_the_readme_re_analyses():
    from agent_run_traces.analysis.store import SpanStore

    held = SpanStore(RESULTS / "heldout" / "spans")
    assert held.counts() == {"spans": 3255, "traces": 200, "runs": 200}
    assert (RESULTS / "heldout" / "truth" / "ground_truth.json").exists()
    assert not list((RESULTS / "heldout" / "spans").glob("*truth*"))


def test_readme_sweep_interval_is_the_wilson_interval_of_the_recorded_sweep():
    from agent_run_traces.sweep import wilson_interval

    sweep = json.loads((RESULTS / "sweep_seeds_100_139.json").read_text())
    lo, hi = wilson_interval(sweep["found"], sweep["faults_injected"])
    assert f"95% interval {lo * 100:.0f}% to {hi * 100:.0f}%" in README
    assert (round(lo, 3), round(hi, 3)) == (0.858, 0.947)
    assert wilson_interval(5, 10) == pytest.approx((0.2366, 0.7634), abs=1e-3)


def test_readme_beside_the_held_out_result_says_it_is_a_favourable_draw():
    row = next(line for line in README.splitlines() if "one held-out seed 4242" in line)
    assert "favourable draw" in row and "4.1" in row and "3.41" in row and "4 of 4 injected faults found" in row
