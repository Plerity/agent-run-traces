"""Run a list of recorded scripts through the instrumented loop and export the spans."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from opentelemetry.sdk.trace.export import SpanExporter

from ..clock import VirtualClock
from ..instrument import Instrumentor
from ..redaction import Redactor
from ..tracing import SeededIdGenerator, new_provider
from .generate import BASE_START_NS
from .replay import run_script

SERVICE_NAME = "synthetic-agent-service"


@dataclass
class ReplayStats:
    runs: int
    outcomes: dict[str, int]
    wall_s: float
    instrumented: bool
    notes: dict[str, Any] = field(default_factory=dict)


def replay_scripts(
    scripts: Sequence[dict[str, Any]],
    exporter: SpanExporter | None,
    *,
    instrument: bool = True,
    id_seed: int = 1,
    capture_content: bool = False,
    batch: bool = True,
) -> ReplayStats:
    clock = VirtualClock(BASE_START_NS)
    provider = None
    if instrument:
        provider = new_provider(
            SERVICE_NAME, exporter=exporter, batch=batch, id_generator=SeededIdGenerator(id_seed),
            resource_attributes={"service.instance.id": "replay"},
        )
        inst = Instrumentor(
            provider.get_tracer("agent_run_traces"), clock=clock, redactor=Redactor(capture_content=capture_content),
            agent_name="synthetic-agent",
        )
    else:
        inst = Instrumentor.disabled(clock=clock)
    outcomes: Counter[str] = Counter()
    t0 = time.perf_counter()
    for script in scripts:
        outcomes[run_script(inst, clock, script)] += 1
    if provider is not None:
        provider.shutdown()  # flushes the batch processor
    wall = time.perf_counter() - t0
    return ReplayStats(runs=len(scripts), outcomes=dict(outcomes), wall_s=wall, instrumented=instrument)
