# Security

## Reporting a problem

Please report a suspected vulnerability privately, through this repository's
"Report a vulnerability" button (GitHub private vulnerability reporting), and
not in a public issue.

Never paste a real credential, a real prompt or a real trace into an issue, a
pull request or a report. To show a problem, use made-up values, as this
project's tests do.

## What this library does and does not protect

`agent-run-traces` writes spans. By default a span holds digests and sizes of
prompts, completions, tool arguments and tool results, not their content. The
error message of an exception is never exported, only its type. Switching
content capture on (`Redactor(capture_content=True)` or the environment variable
`AGENT_RUN_TRACES_CAPTURE_CONTENT=1`) writes prompts, completions, tool arguments
and tool results into span attributes; do that only toward a backend you trust
with that content.

A digest is a truncated SHA-256. A plain hash of a short or guessable value (an
identifier, a yes or no) can be recovered by trying candidates. Set
`AGENT_RUN_TRACES_DIGEST_KEY` to a secret string and digests become an
HMAC-SHA-256 under that key.

Span names, attribute names, tool names, model names, guard rule ids, error
types and the `reason` code you pass to a guard block are exported as given. Do
not put secrets or personal data in them.

The library opens no network connection except the OTLP/HTTP export you
configure and the model call your adapter makes. The provider SDKs read their
keys from the environment (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`); the library
never prints, logs or records them. OTLP request headers
(`OTEL_EXPORTER_OTLP_HEADERS`) are read by the OpenTelemetry exporter and are
not touched by this library.

## Supported versions

The latest release.
