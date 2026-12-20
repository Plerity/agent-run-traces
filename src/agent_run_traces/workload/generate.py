"""Seeded workload generator with injected faults and a ground-truth record.

`generate(seed, n_runs)` returns two separate things:

* `scripts`: one recorded script per run (model steps with token counts and
  timings, tool calls with per-attempt latencies and errors). This is what the
  replay executes. It carries no fault labels.
* `truth`: the injected faults and the decoys, with the runs each one touched.
  It is written to a different directory from the scripts and the spans, and
  only `scoring.py` reads it.

The seed decides which tool is slow for large inputs, which tool fails
intermittently, which task type loops, and which model is slow to first token.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import spec as S

BASE_START_NS = 1_796_115_600_000_000_000  # 2026-12-01T09:00:00Z


@dataclass
class Workload:
    seed: int
    scripts: list[dict[str, Any]]
    truth: dict[str, Any]


def _lognorm(rng: random.Random, median: float, sigma: float) -> float:
    return median * math.exp(rng.gauss(0.0, sigma))


def _input_bytes(rng: random.Random, tool: str) -> int:
    ts = S.TOOLS[tool]
    if ts.large_input_share and rng.random() < ts.large_input_share:
        return int(rng.uniform(400 * 1024, 3 * 1024 * 1024))
    lo, hi = ts.size_kb
    return int(min(hi, max(lo, _lognorm(rng, (lo + hi) / 4, 0.7))) * 1024)


def _attempts(rng: random.Random, tool: str, n_bytes: int, faults: dict[str, Any]) -> list[dict[str, Any]]:
    ts = S.TOOLS[tool]
    kb = n_bytes / 1024
    fail_p = faults["flaky_rate"] if tool == faults["flaky_tool"] else (S.DECOY_FAIL_RATE if tool == faults["decoy_fail_tool"] else 0.0)
    out: list[dict[str, Any]] = []
    for _ in range(S.RETRY_MAX_ATTEMPTS):
        latency = _lognorm(rng, ts.base_s, 0.22) + ts.per_kb_s * kb
        if tool == faults["slow_tool"] and n_bytes > S.LARGE_INPUT_BYTES:
            latency += _lognorm(rng, faults["slow_extra_s"], 0.2) + S.SLOW_LARGE_PER_KB_S * (kb - S.LARGE_INPUT_BYTES / 1024)
        failed = rng.random() < fail_p
        if failed:
            out.append({"latency_s": round(latency * 0.6 + 0.4, 4), "error": "upstream_unavailable"})
        else:
            out.append({"latency_s": round(latency, 4), "error": None})
            break
    return out


def _model_step(rng: random.Random, model: str, faults: dict[str, Any], in_tokens: int, out_tokens: int) -> dict[str, Any]:
    ttft = _lognorm(rng, S.TTFT_BASE_S[model], 0.25) * (1 + in_tokens / 20000)
    if model == faults["slow_model"]:
        ttft *= faults["ttft_factor"]
    decode = out_tokens / S.TOKENS_PER_S[model] * _lognorm(rng, 1.0, 0.1)
    return {"input_tokens": in_tokens, "output_tokens": out_tokens, "ttft_s": round(ttft, 4), "decode_s": round(decode, 4)}


def _plan_run(seed: int, i: int, faults: dict[str, Any], model_for: dict[str, str]) -> dict[str, Any]:
    rng = random.Random(f"{seed}:{i}")
    task = rng.choice(S.TASK_TYPES)
    version = rng.choice(S.PROMPT_VERSIONS)
    model = model_for[task]
    run_id = f"run-{i:04d}"
    looping = task == faults["loop_task"] and version == faults["loop_prompt_version"] and rng.random() < faults["loop_prob"]

    pipeline = S.PIPELINES[task]
    calls: list[dict[str, Any]] = []
    prev_args: dict[str, Any] | None = None
    for tool, repeat_prev in pipeline:
        if repeat_prev and prev_args is not None:
            args = dict(prev_args)
        else:
            args = {"ref": f"{tool[:3]}-{rng.randrange(10000):04d}", "n_bytes": _input_bytes(rng, tool)}
        calls.append({"name": tool, "arguments": args})
        prev_args = args
    if looping:
        calls = [calls[0]] * (S.REPEAT_CALL_LIMIT + 1)  # the guard stops the 5th identical call

    steps: list[dict[str, Any]] = []
    tools: dict[str, dict[str, Any]] = {}
    context_tokens = S.SYSTEM_TOKENS[task] + rng.randint(60, 200)
    outcome = "success"
    executed = 0
    for n, call in enumerate(calls):
        call_id = f"call_{i:04d}_{n}"
        out_tokens = rng.randint(30, 90)
        step = _model_step(rng, model, faults, context_tokens, out_tokens)
        step.update(finish_reason="tool_calls", response_id=f"resp_{i:04d}_{n}", tool_call={"id": call_id, **call})
        steps.append(step)
        context_tokens += out_tokens
        seen_before = sum(1 for c in calls[:n] if c == call)
        if seen_before >= S.REPEAT_CALL_LIMIT:
            outcome = "guard_blocked"
            break
        attempts = _attempts(rng, call["name"], call["arguments"]["n_bytes"], faults)
        result_bytes = rng.randint(*S.TOOLS[call["name"]].result_bytes)
        tools[call_id] = {"name": call["name"], "arguments": call["arguments"], "attempts": attempts, "result_bytes": result_bytes}
        executed += 1
        context_tokens += result_bytes // 4 + 30
        if attempts[-1]["error"] is not None:
            outcome = "tool_failed"
            break
    lo, hi = S.FINAL_OUT_TOKENS[task]
    final_out = rng.randint(lo, hi)
    final = _model_step(rng, model, faults, context_tokens, final_out)
    final.update(finish_reason="stop", response_id=f"resp_{i:04d}_final", tool_call=None)
    steps.append(final)
    return {
        "run_id": run_id, "task_type": task, "prompt_version": version, "model": model,
        "start_offset_s": round(i * 75 + rng.uniform(0, 40), 3), "steps": steps, "tools": tools,
        "expected_outcome": outcome, "_looping": looping,
    }


def generate(seed: int, n_runs: int = 200) -> Workload:
    rng = random.Random(f"faults:{seed}")
    faults = {
        "slow_tool": rng.choice(["parse_document", "resize_image"]),
        "flaky_tool": rng.choice(["lookup_inventory", "fetch_record"]),
        "flaky_rate": round(rng.uniform(*S.FLAKY_FAIL_RATE), 3),
        "decoy_fail_tool": rng.choice(["calc_quote", "search_index"]),
        "loop_task": rng.choice(S.TASK_TYPES),
        "loop_prompt_version": "v2",
        "slow_model": rng.choice(S.MODELS),
        "ttft_factor": round(rng.uniform(*S.SLOW_TTFT_FACTOR), 2),
        "slow_extra_s": round(rng.uniform(*S.SLOW_LARGE_EXTRA_S), 2),
        "loop_prob": round(rng.uniform(*S.LOOP_PROB_ON_BAD_PROMPT), 2),
    }
    # Each model serves at least one task type; the assignment is shuffled by seed.
    pool = [S.MODELS[0], S.MODELS[0], S.MODELS[1], S.MODELS[1], S.MODELS[2]]
    rng.shuffle(pool)
    model_for = dict(zip(S.TASK_TYPES, pool, strict=True))

    planned = [_plan_run(seed, i, faults, model_for) for i in range(n_runs)]
    scripts = [{k: v for k, v in p.items() if k != "_looping"} for p in planned]

    big = S.LARGE_INPUT_BYTES
    slow_runs = sorted({
        p["run_id"] for p in planned for t in p["tools"].values()
        if t["name"] == faults["slow_tool"] and t["arguments"]["n_bytes"] > big
    })
    flaky_runs = sorted({
        p["run_id"] for p in planned for t in p["tools"].values()
        if t["name"] == faults["flaky_tool"] and any(a["error"] for a in t["attempts"])
    })
    loop_runs = sorted(p["run_id"] for p in planned if p["expected_outcome"] == "guard_blocked")
    slow_model_runs = sorted(p["run_id"] for p in planned if p["model"] == faults["slow_model"])
    truth = {
        "seed": seed,
        "n_runs": n_runs,
        "faults": [
            {"id": "F1", "kind": "slow_large_input", "subject": faults["slow_tool"],
             "detail": {"input_bytes_over": big, "extra_seconds_median": faults["slow_extra_s"]}, "affected_runs": slow_runs},
            {"id": "F2", "kind": "intermittent_failure", "subject": faults["flaky_tool"],
             "detail": {"attempt_failure_rate": faults["flaky_rate"]}, "affected_runs": flaky_runs},
            {"id": "F3", "kind": "tool_loop", "subject": faults["loop_task"],
             "detail": {"prompt_version": faults["loop_prompt_version"], "loop_probability": faults["loop_prob"]},
             "affected_runs": loop_runs},
            {"id": "F4", "kind": "slow_ttft", "subject": faults["slow_model"],
             "detail": {"ttft_factor": faults["ttft_factor"]}, "affected_runs": slow_model_runs},
        ],
        "decoys": [
            {"false_alarm_kind": "slow_large_input", "subject": "export_report", "note": "slow at every input size"},
            {"false_alarm_kind": "intermittent_failure", "subject": faults["decoy_fail_tool"], "note": f"{S.DECOY_FAIL_RATE:.0%} attempt failures"},
            {"false_alarm_kind": None, "subject": "plan_trip", "note": "large prompt, no fault"},
            {"false_alarm_kind": "tool_loop", "subject": "quote_order", "note": "one repeated call, below the guard limit"},
        ],
    }
    return Workload(seed=seed, scripts=scripts, truth=truth)


def write_workload(wl: Workload, workload_dir: str | Path, truth_dir: str | Path) -> tuple[Path, Path]:
    wdir, tdir = Path(workload_dir), Path(truth_dir)
    wdir.mkdir(parents=True, exist_ok=True)
    tdir.mkdir(parents=True, exist_ok=True)
    scripts_path = wdir / "scripts.jsonl"
    with scripts_path.open("w", encoding="utf-8") as fh:
        for s in wl.scripts:
            fh.write(json.dumps(s, sort_keys=True, separators=(",", ":")) + "\n")
    truth_path = tdir / "ground_truth.json"
    truth_path.write_text(json.dumps(wl.truth, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return scripts_path, truth_path


def read_scripts(path: str | Path) -> list[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
