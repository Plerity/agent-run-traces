"""scripts/with_collector.sh never runs a command against a listener that is not its own Collector."""

from __future__ import annotations

import os
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "with_collector.sh"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run(tmp_path: Path, otelcol: str, port: int, marker: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "OTELCOL": otelcol, "OTLP_HTTP_PORT": str(port)}
    return subprocess.run(
        ["bash", str(SCRIPT), str(tmp_path / "out"), "touch", str(marker)],
        capture_output=True, text=True, env=env, timeout=60,
    )


def test_a_port_held_by_another_listener_stops_the_script_before_anything_starts(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        marker = tmp_path / "ran"
        res = _run(tmp_path, "/bin/true", port, marker)
    assert res.returncode == 1
    assert "already accepts connections" in res.stderr
    assert not marker.exists(), "the command ran against someone else's listener"
    assert not (tmp_path / "out" / "collector.log").exists(), "a Collector was started anyway"


def test_a_collector_that_exits_at_once_stops_the_script_before_the_command(tmp_path):
    marker = tmp_path / "ran"
    res = _run(tmp_path, "/bin/false", _free_port(), marker)
    assert res.returncode == 1
    assert "did not start" in res.stderr
    assert not marker.exists()


def test_a_collector_that_cannot_bind_does_not_let_the_command_run(tmp_path):
    """A fake Collector that dies a moment after start-up, as a real one does when the bind fails."""
    fake = tmp_path / "fake_collector.sh"
    fake.write_text("#!/bin/sh\nsleep 0.2\nexit 1\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    marker = tmp_path / "ran"
    res = _run(tmp_path, str(fake), _free_port(), marker)
    assert res.returncode == 1 and not marker.exists()


def test_the_command_runs_when_its_own_collector_is_up(tmp_path):
    listener_py = tmp_path / "listen.py"
    listener_py.write_text(
        "import os, socket, time\n"
        "s = socket.socket(); s.bind(('127.0.0.1', int(os.environ['OTLP_HTTP_PORT']))); s.listen(5)\n"
        "time.sleep(30)\n"
    )
    fake = tmp_path / "fake_collector.sh"
    fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{listener_py}"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    marker = tmp_path / "ran"
    t0 = time.time()
    res = _run(tmp_path, str(fake), _free_port(), marker)
    assert res.returncode == 0, res.stderr
    assert marker.exists()
    assert time.time() - t0 < 25, "the Collector was not stopped when the command ended"


@pytest.mark.parametrize("name", ["with_collector.sh", "run_evaluation.sh"])
def test_scripts_parse(name):
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts" / name)], capture_output=True).returncode == 0


def _fake_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    shutil.copytree(ROOT / "scripts", tree / "scripts")
    shutil.copytree(ROOT / "otelcol", tree / "otelcol")
    (tree / "results" / "heldout").mkdir(parents=True)
    (tree / "results" / "heldout" / "shipped.txt").write_text("recorded\n")
    return tree


def _evaluation(tree: Path, otelcol: str, port: int) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "OTELCOL": otelcol, "OTLP_HTTP_PORT": str(port), "PYTHONPATH": str(ROOT / "src"),
           "AGENT_RUN_TRACES": f"{sys.executable} -m agent_run_traces.cli"}
    return subprocess.run(["bash", str(tree / "scripts" / "run_evaluation.sh"), "7", "5"],
                          capture_output=True, text=True, env=env, timeout=120)


def test_the_evaluation_script_leaves_shipped_results_alone_when_the_port_is_held(tmp_path):
    tree = _fake_tree(tmp_path)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        res = _evaluation(tree, "/bin/true", listener.getsockname()[1])
    assert res.returncode == 1 and "already accepts connections" in res.stderr
    assert "Nothing was changed" in res.stderr, "the early check, before anything is generated, did not run"
    assert (tree / "results" / "heldout" / "shipped.txt").read_text() == "recorded\n"
    assert not (tree / "results" / "heldout.new").exists()


def test_the_evaluation_script_leaves_shipped_results_alone_when_a_later_step_fails(tmp_path):
    tree = _fake_tree(tmp_path)
    res = _evaluation(tree, "/bin/false", _free_port())  # passes the early checks, then its Collector does not start
    assert res.returncode != 0
    assert (tree / "results" / "heldout" / "shipped.txt").read_text() == "recorded\n"
    assert not (tree / "results" / "heldout.new").exists(), "a half-written folder was left behind"


def test_the_evaluation_script_refuses_a_missing_collector_binary_before_changing_anything(tmp_path):
    tree = _fake_tree(tmp_path)
    res = _evaluation(tree, str(tmp_path / "no_such_binary"), _free_port())
    assert res.returncode == 1 and "Nothing was changed" in res.stderr
    assert (tree / "results" / "heldout" / "shipped.txt").exists()


def test_the_code_hash_does_not_depend_on_the_locale():
    import hashlib

    results = {}
    for locale in ("C", "en_US.UTF-8", "tr_TR.UTF-8"):
        env = {**os.environ, "LC_ALL": locale, "LANG": locale}
        res = subprocess.run(["bash", str(ROOT / "scripts" / "code_hash.sh")], capture_output=True, text=True, env=env, timeout=60)
        assert res.returncode == 0, res.stderr
        results[locale] = res.stdout.strip()
    assert len(set(results.values())) == 1, results
    base = ROOT / "src" / "agent_run_traces"
    names = sorted([*(f"analysis/{p.name}" for p in (base / "analysis").glob("*.py")),
                    *(f"analysis/sql/{p.name}" for p in (base / "analysis" / "sql").glob("*.sql")),
                    "workload/spec.py", "workload/generate.py"], key=lambda n: n.encode())
    lines = "".join(f"{hashlib.sha256((base / n).read_bytes()).hexdigest()}  {n}\n" for n in names)
    assert results["C"] == hashlib.sha256(lines.encode()).hexdigest()
