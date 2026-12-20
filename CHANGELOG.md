# Changelog

## 0.1.0

First release.

* Instrumentation: `Instrumentor` with a run span, model-call spans (time to first
  chunk, tokens, finish reason, streaming milestones as span events), tool spans
  with retries and backoff spans, and guard-decision spans. Redaction on by default.
* Adapters for the Anthropic SDK and for OpenAI-compatible endpoints.
* A seeded synthetic workload with four injected faults, recorded scripts for
  replay without a model, and a separate ground-truth file.
* DuckDB analysis of exported OTLP/JSON span files, four fault detectors, a
  blind-check scorer, an attribute-coverage check, an overhead measurement.
* A text and SVG waterfall renderer, a Collector configuration, a compose file for
  a local trace viewer (not run on the build machine).
* Attribute names pinned to the OpenTelemetry GenAI semantic conventions v0.1.0.
