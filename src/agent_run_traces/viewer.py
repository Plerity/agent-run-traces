"""A small renderer for one run: an indented text tree and an SVG waterfall.

It reads the exported span files through DuckDB, so it draws what a backend would
receive. It exists for the README images and the demo; a real trace viewer (see
`docker/compose.yaml`) shows the same spans.
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from pathlib import Path
from typing import Any

from .analysis.store import SpanStore

_RANK = {"invoke_agent": 0, "guard": 1, "chat": 2, "execute_tool": 2, "backoff": 3}
_COLOR = {
    "invoke_agent": "#3b4252", "chat": "#4c78a8", "execute_tool": "#f58518", "guard": "#7f7f7f", "backoff": "#e0b400",
}
_ERR = "#d62728"


def load_run(store: SpanStore, run_id: str) -> list[dict[str, Any]]:
    cur = store.con.execute(
        "SELECT s.span_id, s.parent_span_id, s.name, s.op, s.start_ns, s.end_ns, s.duration_s, s.status, s.attrs "
        "FROM spans s JOIN runs r USING (trace_id) WHERE r.run_id = ?",
        [run_id],
    )
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    if not rows:
        raise KeyError(f"no run {run_id!r} in the span files")
    rows.sort(key=lambda r: (r["start_ns"], _RANK.get(r["op"], 9), -r["end_ns"]))
    return rows


def _kib(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    return f"{n / 1024:.0f} KiB" if n < 1024 * 1024 else f"{n / 1048576:.1f} MiB"


def _detail(r: dict[str, Any]) -> str:
    a = r["attrs"]
    op = r["op"]
    if op == "chat":
        bits = []
        if "gen_ai.response.time_to_first_chunk" in a:
            bits.append(f"first chunk {float(a['gen_ai.response.time_to_first_chunk']):.2f} s")
        bits.append(f"in {a.get('gen_ai.usage.input_tokens', '?')} out {a.get('gen_ai.usage.output_tokens', '?')}")
        bits.append(a.get("gen_ai.response.finish_reasons", a.get("error.type", "")))
        return "  ".join(b for b in bits if b)
    if op == "execute_tool":
        bits = []
        if "agent_run.tool.input.size_bytes" in a:
            bits.append(f"input {_kib(int(a['agent_run.tool.input.size_bytes']))}")
        if int(a.get("agent_run.retry.attempt", "1")) > 1:
            bits.append(f"attempt {a['agent_run.retry.attempt']}")
        if "error.type" in a:
            bits.append(f"FAILED {a['error.type']}")
        return "  ".join(bits)
    if op == "guard":
        d = a.get("agent_run.guard.decision", "?")
        return d.upper() + (f" ({a['agent_run.guard.reason']})" if d == "blocked" and "agent_run.guard.reason" in a else "")
    if op == "backoff":
        return f"wait {float(a['agent_run.backoff.seconds']):.2f} s"
    if op == "invoke_agent":
        return f"{a.get('agent_run.task.type', '')}  outcome {a.get('agent_run.run.outcome', '?')}  tokens in {a.get('gen_ai.usage.input_tokens', '?')} out {a.get('gen_ai.usage.output_tokens', '?')}"
    return ""


def render_tree(rows: Sequence[dict[str, Any]], width: int = 36) -> str:
    t0 = min(r["start_ns"] for r in rows)
    total = max(r["end_ns"] for r in rows) - t0 or 1
    ids = {r["span_id"] for r in rows}
    kids: dict[str | None, list[dict[str, Any]]] = {}
    for r in rows:
        parent = r["parent_span_id"] if r["parent_span_id"] in ids else None
        kids.setdefault(parent, []).append(r)
    slowest_tool = max((r for r in rows if r["op"] == "execute_tool"), key=lambda r: r["duration_s"], default=None)
    lines: list[str] = []

    def bar(r: dict[str, Any]) -> str:
        off = round((r["start_ns"] - t0) / total * width)
        ln = max(1, round((r["end_ns"] - r["start_ns"]) / total * width))
        ch = "#" if r["op"] == "execute_tool" else "="
        return "." * off + ch * min(ln, width - off) + "." * max(0, width - off - ln)

    def walk(parent: str | None, depth: int) -> None:
        for r in kids.get(parent, []):
            label = ("  " * depth) + r["name"]
            mark = "   <-- slowest tool call" if r is slowest_tool and r["duration_s"] >= 1.0 else ""
            lines.append(f"{label:<44} {r['duration_s']:>7.2f} s |{bar(r)}| {_detail(r)}{mark}")
            walk(r["span_id"], depth + 1)

    walk(None, 0)
    return "\n".join(lines)


def render_tree_for(paths: str | Path | Sequence[str | Path], run_id: str) -> str:
    return render_tree(load_run(SpanStore(paths), run_id))


def render_svg(rows: Sequence[dict[str, Any]], title: str) -> str:
    left, plot_w, row_h, top = 330, 760, 20, 56
    t0 = min(r["start_ns"] for r in rows)
    total_ns = max(r["end_ns"] for r in rows) - t0 or 1
    total_s = total_ns / 1e9
    h = top + row_h * len(rows) + 52
    w = left + plot_w + 24
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
        'font-family="ui-monospace,Menlo,Consolas,monospace" font-size="11">',
        f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
        f'<text x="12" y="22" font-size="14" font-weight="bold" fill="#222">{escape(title)}</text>',
    ]
    step = next((s for s in (0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1800, 3600) if total_s / s <= 10), 7200)
    tick = 0.0
    while tick <= total_s + 1e-9:
        x = left + tick / total_s * plot_w
        out.append(f'<line x1="{x:.1f}" y1="{top - 8}" x2="{x:.1f}" y2="{top + row_h * len(rows)}" stroke="#e5e5e5"/>')
        out.append(f'<text x="{x:.1f}" y="{top - 14}" text-anchor="middle" fill="#666">{tick:g} s</text>')
        tick += step
    ids = {r["span_id"] for r in rows}
    depth_of: dict[str, int] = {}
    for r in rows:
        p = r["parent_span_id"]
        depth_of[r["span_id"]] = depth_of[p] + 1 if p in depth_of else (0 if p not in ids else 1)
    for i, r in enumerate(rows):
        y = top + i * row_h
        x = left + (r["start_ns"] - t0) / total_ns * plot_w
        bw = max(2.0, (r["end_ns"] - r["start_ns"]) / total_ns * plot_w)
        failed = r["status"] == "ERROR" or "error.type" in r["attrs"] or r["attrs"].get("agent_run.guard.decision") == "blocked"
        fill = _ERR if failed else _COLOR.get(r["op"], "#999")
        if i % 2 == 0:
            out.append(f'<rect x="0" y="{y}" width="{w}" height="{row_h}" fill="#fafafa"/>')
        label = ("  " * depth_of[r["span_id"]] + r["name"])[:42]
        out.append(f'<text x="12" y="{y + 14}" fill="#222" xml:space="preserve">{escape(label)}</text>')
        out.append(f'<rect x="{x:.1f}" y="{y + 3}" width="{bw:.1f}" height="{row_h - 6}" fill="{fill}" rx="2"/>')
        note = f"{r['duration_s']:.2f} s  {_detail(r)}"
        tx, anchor, ink = x + bw + 6, "start", "#444"
        if bw > plot_w * 0.6:
            tx, anchor, ink = x + 8, "start", "#ffffff"  # a bar this wide carries its own note
        elif tx > left + plot_w - 200:
            tx, anchor = x - 6, "end"
        out.append(f'<text x="{tx:.1f}" y="{y + 14}" fill="{ink}" text-anchor="{anchor}">{escape(note[:95])}</text>')
    ly = top + row_h * len(rows) + 22
    lx = 12
    for name, col in (("model call", _COLOR["chat"]), ("tool attempt", _COLOR["execute_tool"]), ("guard decision", _COLOR["guard"]),
                      ("retry backoff", _COLOR["backoff"]), ("failed or blocked", _ERR)):
        out.append(f'<rect x="{lx}" y="{ly - 9}" width="12" height="12" fill="{col}" rx="2"/>')
        out.append(f'<text x="{lx + 18}" y="{ly + 1}" fill="#444">{name}</text>')
        lx += 150
    out.append("</svg>")
    return "\n".join(out) + "\n"


def render_svg_for(paths: str | Path | Sequence[str | Path], run_id: str) -> str:
    rows = load_run(SpanStore(paths), run_id)
    root = next(r for r in rows if r["op"] == "invoke_agent")
    a = root["attrs"]
    return render_svg(rows, f"{run_id}  {a.get('agent_run.task.type', '')}  outcome {a.get('agent_run.run.outcome', '')}  {root['duration_s']:.1f} s")
