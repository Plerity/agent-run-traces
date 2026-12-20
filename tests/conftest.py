from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from agent_run_traces.clock import VirtualClock  # noqa: E402
from agent_run_traces.instrument import Instrumentor  # noqa: E402
from agent_run_traces.redaction import Redactor  # noqa: E402
from agent_run_traces.tracing import SeededIdGenerator, new_provider  # noqa: E402
from agent_run_traces.workload.generate import generate, write_workload  # noqa: E402


class Traced:
    def __init__(self, capture_content: bool = False) -> None:
        self.exporter = InMemorySpanExporter()
        self.provider = new_provider(exporter=self.exporter, batch=False, id_generator=SeededIdGenerator(5))
        self.clock = VirtualClock(1_800_000_000_000_000_000)
        self.inst = Instrumentor(
            self.provider.get_tracer("test"), clock=self.clock, redactor=Redactor(capture_content=capture_content, digest_key=None),
            agent_name="test-agent",
        )

    @property
    def spans(self):
        return list(self.exporter.get_finished_spans())

    def by_op(self, op: str):
        return [s for s in self.spans if s.attributes.get("gen_ai.operation.name") == op]


@pytest.fixture
def traced() -> Traced:
    return Traced()


@pytest.fixture
def traced_capture() -> Traced:
    return Traced(capture_content=True)


@pytest.fixture(scope="session")
def small_workload(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("wl")
    wl = generate(11, 40)
    write_workload(wl, root / "workload", root / "truth")
    return wl, root
