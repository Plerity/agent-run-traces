"""Tracer provider setup, a seeded id generator and file/counting exporters.

`configure_tracing` is the one function an application calls. With no argument
it sends spans over OTLP/HTTP to whatever the standard environment variables
name (`OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`), which is how
a hosted backend is reached: one endpoint and one header, nothing in code.
"""

from __future__ import annotations

import base64
import json
import random
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from google.protobuf.json_format import MessageToDict
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.id_generator import IdGenerator

INSTRUMENTATION_SCOPE = "agent_run_traces"


class SeededIdGenerator(IdGenerator):
    """Deterministic trace and span ids, so a replayed workload exports identical ids."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed)
        self._lock = threading.Lock()

    def _bits(self, n: int) -> int:
        with self._lock:
            value = 0
            while value == 0:
                value = self._rng.getrandbits(n)
            return value

    def generate_span_id(self) -> int:
        return self._bits(64)

    def generate_trace_id(self) -> int:
        return self._bits(128)


def _hexify_ids(node: Any) -> None:
    """protobuf JSON encodes bytes as base64; OTLP/JSON wants hex for the id fields."""
    if isinstance(node, dict):
        for key, val in node.items():
            if key in {"traceId", "spanId", "parentSpanId"} and isinstance(val, str):
                node[key] = base64.b64decode(val).hex()
            else:
                _hexify_ids(val)
    elif isinstance(node, list):
        for item in node:
            _hexify_ids(item)


def spans_to_otlp_json(spans: Sequence[ReadableSpan]) -> dict[str, Any]:
    doc = MessageToDict(encode_spans(spans))
    _hexify_ids(doc)
    return doc


class OtlpJsonFileExporter(SpanExporter):
    """Appends one OTLP/JSON `resourceSpans` document per line, the same shape the
    OpenTelemetry Collector's file exporter writes, so one reader handles both."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        line = json.dumps(spans_to_otlp_json(spans), separators=(",", ":"))
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


class CountingExporter(SpanExporter):
    """Wraps an exporter (or none) and counts spans and OTLP/protobuf request bytes."""

    def __init__(self, inner: SpanExporter | None = None) -> None:
        self.inner = inner
        self.spans = 0
        self.proto_bytes = 0
        self.batches = 0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.spans += len(spans)
        self.batches += 1
        self.proto_bytes += len(encode_spans(spans).SerializeToString())
        return self.inner.export(spans) if self.inner else SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        if self.inner:
            self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.inner.force_flush(timeout_millis) if self.inner else True


def new_provider(
    service_name: str = "agent-run-traces",
    *,
    exporter: SpanExporter | None = None,
    batch: bool = True,
    id_generator: IdGenerator | None = None,
    resource_attributes: dict[str, Any] | None = None,
    max_queue_size: int = 65536,
) -> TracerProvider:
    resource = Resource.create({"service.name": service_name, **(resource_attributes or {})})
    provider = TracerProvider(resource=resource, id_generator=id_generator) if id_generator else TracerProvider(resource=resource)
    if exporter is not None:
        if batch:
            provider.add_span_processor(
                BatchSpanProcessor(exporter, max_queue_size=max_queue_size, schedule_delay_millis=250, max_export_batch_size=512)
            )
        else:
            provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider


def configure_tracing(
    service_name: str = "agent-run-traces", *, endpoint: str | None = None, headers: dict[str, str] | None = None,
    id_generator: IdGenerator | None = None, set_global: bool = True,
) -> TracerProvider:
    """OTLP/HTTP provider. Endpoint and headers default to the standard OTEL_EXPORTER_OTLP_* variables."""
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    exporter = OTLPSpanExporter(endpoint=endpoint, headers=headers) if (endpoint or headers) else OTLPSpanExporter()
    provider = new_provider(service_name, exporter=exporter, id_generator=id_generator)
    if set_global:
        trace.set_tracer_provider(provider)
    return provider


class MultiExporter(SpanExporter):
    """Send every batch to several exporters (for example a file and an OTLP endpoint)."""

    def __init__(self, exporters: Sequence[SpanExporter]) -> None:
        self.exporters = list(exporters)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        results = [e.export(spans) for e in self.exporters]
        return SpanExportResult.SUCCESS if all(r is SpanExportResult.SUCCESS for r in results) else SpanExportResult.FAILURE

    def shutdown(self) -> None:
        for e in self.exporters:
            e.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return all(e.force_flush(timeout_millis) for e in self.exporters)
