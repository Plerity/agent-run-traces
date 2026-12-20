"""agent-run-traces: one OpenTelemetry trace per agent run, and DuckDB analysis of the exported spans.

Names are imported on first use, so `agent_run_traces.analysis` (which needs only
DuckDB) does not import OpenTelemetry.
"""

from __future__ import annotations

import importlib
from typing import Any

__version__ = "0.1.0"

_EXPORTS = {
    "SystemClock": "clock", "VirtualClock": "clock",
    "Instrumentor": "instrument", "RetryPolicy": "instrument", "ToolError": "instrument",
    "Redactor": "redaction",
    "OtlpJsonFileExporter": "tracing", "SeededIdGenerator": "tracing",
    "configure_tracing": "tracing", "new_provider": "tracing",
}

__all__ = sorted([*_EXPORTS, "__version__"])


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module 'agent_run_traces' has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__name__}.{module}"), name)
