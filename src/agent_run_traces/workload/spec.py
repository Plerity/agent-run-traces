"""The synthetic workload's fixed parts: task types, tools, models.

Everything here is invented. What changes with the seed is which tool, task type
and model carries each injected fault (see `generate.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

TASK_TYPES = ["condense_doc", "triage_ticket", "quote_order", "plan_trip", "process_upload"]

# (tool, repeat_previous_arguments). `repeat_previous_arguments` makes a benign
# repeated call (below the guard's repeat limit) that a loop detector must not flag.
PIPELINES: dict[str, list[tuple[str, bool]]] = {
    "condense_doc": [("fetch_record", False), ("parse_document", False), ("resize_image", False)],
    "triage_ticket": [("search_index", False), ("fetch_record", False), ("search_index", False)],
    "quote_order": [("lookup_inventory", False), ("calc_quote", False), ("calc_quote", True)],
    "plan_trip": [
        ("search_index", False), ("lookup_inventory", False), ("calc_quote", False),
        ("search_index", False), ("export_report", False),
    ],
    "process_upload": [("resize_image", False), ("parse_document", False), ("export_report", False)],
}

# Prompt size by task type. plan_trip is expensive by design: it is a decoy for
# any "most tokens" reading that mistakes a heavy task for a fault.
SYSTEM_TOKENS = {"condense_doc": 600, "triage_ticket": 900, "quote_order": 700, "plan_trip": 3200, "process_upload": 800}
FINAL_OUT_TOKENS = {"condense_doc": (140, 320), "triage_ticket": (90, 220), "quote_order": (80, 200),
                    "plan_trip": (450, 900), "process_upload": (60, 160)}

MODELS = ["synth-small-1", "synth-mid-1", "synth-large-1"]
TTFT_BASE_S = {"synth-small-1": 0.30, "synth-mid-1": 0.45, "synth-large-1": 0.70}
TOKENS_PER_S = {"synth-small-1": 140.0, "synth-mid-1": 85.0, "synth-large-1": 48.0}
SLOW_TTFT_FACTOR = (2.0, 4.5)

PROMPT_NAME = "agent_system"
PROMPT_VERSIONS = ["v1", "v2"]


@dataclass(frozen=True)
class ToolSpec:
    base_s: float  # median latency with a tiny input
    per_kb_s: float  # latency added per KB of input (the tool's own, legitimate scaling)
    size_kb: tuple[float, float]  # typical input size range, KB
    result_bytes: tuple[int, int]
    large_input_share: float = 0.0  # share of calls whose input is large (400 KB to 3 MB)


TOOLS: dict[str, ToolSpec] = {
    "search_index": ToolSpec(0.18, 0.0, (0.2, 2.0), (400, 2400)),
    "fetch_record": ToolSpec(0.12, 0.00002, (0.5, 20.0), (300, 3000)),
    "lookup_inventory": ToolSpec(0.25, 0.0, (0.1, 1.0), (200, 1200)),
    "calc_quote": ToolSpec(0.06, 0.0, (0.1, 1.5), (150, 600)),
    "parse_document": ToolSpec(0.15, 0.00015, (8.0, 300.0), (800, 4000), 0.2),
    "resize_image": ToolSpec(0.25, 0.0002, (20.0, 300.0), (300, 1500), 0.2),
    "export_report": ToolSpec(1.8, 0.00002, (20.0, 400.0), (600, 3000), 0.0),
}

# Fault parameters.
LARGE_INPUT_BYTES = 512 * 1024
SLOW_LARGE_EXTRA_S = (0.8, 2.5)
SLOW_LARGE_PER_KB_S = 0.002
FLAKY_FAIL_RATE = (0.15, 0.45)
DECOY_FAIL_RATE = 0.03
LOOP_PROB_ON_BAD_PROMPT = (0.35, 0.85)

# The agent's own policy (shared by the generator, which plans the run, and the loop).
RETRY_MAX_ATTEMPTS = 3
RETRY_BACKOFF_S = 0.25
REPEAT_CALL_LIMIT = 4
