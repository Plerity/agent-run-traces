"""Load exported span files into DuckDB and run the named queries.

This module needs only DuckDB and the files. It never reads anything but the
span files it is given.
"""

from __future__ import annotations

from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import Any

try:
    import duckdb
except ImportError as exc:  # the core install does not carry DuckDB
    raise ImportError('this needs DuckDB: pip install "agent-run-traces[analysis]"') from exc

SQL_PACKAGE = "agent_run_traces.analysis"


class NoSpansError(ValueError):
    """The input held no spans, so any analysis of it would read as a clean bill of health."""


def _sql(name: str) -> str:
    return resources.files(SQL_PACKAGE).joinpath("sql", f"{name}.sql").read_text(encoding="utf-8")


def expand_inputs(paths: str | Path | Sequence[str | Path]) -> list[str]:
    """A directory becomes its *.jsonl and *.jsonl.gz files; a file or glob is kept as given."""
    items = [paths] if isinstance(paths, (str, Path)) else list(paths)
    out: list[str] = []
    for item in items:
        p = Path(item)
        if p.is_dir():
            out += sorted(str(f) for f in [*p.glob("*.jsonl"), *p.glob("*.jsonl.gz")])
        elif any(ch in str(item) for ch in "*?[") or p.exists():
            out.append(str(item))
        else:
            raise FileNotFoundError(f"no such span file or directory: {item}")
    if not out:
        raise FileNotFoundError("no span files found")
    seen: set[str] = set()
    unique = []
    for f in out:  # the same file named twice (directly and through its directory) would double every count
        key = str(Path(f).resolve()) if Path(f).exists() else f
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


class SpanStore:
    def __init__(self, paths: str | Path | Sequence[str | Path]) -> None:
        self.files = expand_inputs(paths)
        self.con = duckdb.connect(":memory:")
        script = _sql("00_spans")
        for stmt in (s.strip() for s in script.split(";\n")):
            body = stmt[stmt.index("CREATE"):] if "CREATE" in stmt else ""
            if not body:
                continue
            if "$1" in body:
                self.con.execute(body, [self.files])
            else:
                self.con.execute(body)
        if int(self.scalar("SELECT count(*) FROM span_rows")) == 0:
            raise NoSpansError(f"no OTLP/JSON spans found in {len(self.files)} file(s); is this the span directory?")

    def query(self, name: str) -> list[dict[str, Any]]:
        cur = self.con.execute(_sql(name))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    def scalar(self, sql: str) -> Any:
        return self.con.execute(sql).fetchone()[0]

    def multi_run_traces(self) -> list[dict[str, Any]]:
        """Traces that hold more than one run. Run-level queries leave them out rather than merge their runs."""
        rows = self.con.execute("SELECT trace_id, runs FROM multi_run_traces ORDER BY trace_id").fetchall()
        return [
            {"trace_id": t, "runs": int(n), "status": "more than one run in this trace: not analysed"} for t, n in rows
        ]

    def counts(self) -> dict[str, int]:
        return {
            "spans": int(self.scalar("SELECT count(*) FROM spans")),
            "traces": int(self.scalar("SELECT count(DISTINCT trace_id) FROM spans")),
            "runs": int(self.scalar("SELECT count(*) FROM runs")),
        }
