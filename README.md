# agent-run-traces

## Results

Run date 2026-12-17. Every number in the tables below was written by this repository's own commands into the files named in the last column, and `tests/test_examples.py` checks the README against those files. Where a sentence quotes an earlier run, it says so.

| What was measured | Result | Where |
|---|---|---|
| Blind fault recovery over 40 seeds (100 to 139, 100 runs each, four injected faults per seed), run after the held-out result with no change to the analysis | 146 of 160 found (91%; 95% interval 86% to 95%, treating the 160 faults as independent trials, which they are not quite), 14 missed, 0 false alarms. Ten of the 14 misses are one fault kind (slow model); see [Failure analysis](#failure-analysis) | `results/sweep_seeds_100_139.json` |
| Blind fault recovery on the one held-out seed 4242 (200 runs, 3,255 spans, read from a local OpenTelemetry Collector's file output). **A favourable draw:** the seed drew a slow-model factor of 4.1, while all 11 slow-model misses across the 48 development and sweep seeds were at a factor of 3.41 or less. The faults are the same four kinds from the same generator as the development ones, differing by seed only | 4 of 4 injected faults found, 0 missed, 0 false alarms | `results/heldout/blind_check.json` |
| Same check on the 8 development seeds (11 to 18), which the analysis was built against | 30 of 32 found, 2 missed, 0 false alarms | `results/sweep_dev_seeds_11_18.json` |
| Attribute coverage, held-out run | 3,255 of 3,255 exported spans carry every required attribute (100%) | `results/heldout/schema_coverage.json` |
| Overhead, 200 runs, instrumentation off against on, median of 7 passes, Python 3.12.3 | 0.18 ms per run off; 2.05 ms per run on (spans built and encoded); 2.22 ms per run on with OTLP/HTTP export to a local Collector. Added: 1.9 to 2.0 ms per run, about 115 to 125 microseconds per span, 16.3 spans per run. An identical earlier run the same day gave 1.5 to 1.7 ms added; the machine was shared with other jobs, so expect that spread | `results/heldout/overhead.json` |
| Exported size, same workload | 8,311 bytes per run as OTLP protobuf; 16,873 bytes per run as OTLP/JSON lines; 939 bytes per run gzipped | `results/heldout/overhead.json` |
| Redaction by default | a test puts distinctive strings in a prompt, a tool argument, a tool result, a completion and an exception message, and checks that none reaches an exported span; passes | `tests/test_redaction.py` |
| Test suite | 114 passed, offline, no network | `tests/` |

How to read the first three rows:

* **What the diagnosis can see.** The analysis takes span files and nothing else: no ground-truth file, workload script, seed or run label reaches it. Tests check the imports and the source, run it with the truth file unreadable, and feed it the held-out spans with the file name, the directory, the resource attributes and every run id replaced by neutral values, expecting the same findings (`tests/test_review_fixes.py`, with the import and source checks in `tests/test_workload_and_analysis.py`). That is a structural separation inside one repository and not a sandbox, and the detectors were written knowing the four fault kinds and the generator's parameters (see "What was and was not seen during development").
* **The held-out faults are the same four kinds as the development faults**, from the same generator with the same strength ranges. Only the seed differs, which moves which tool, task type and model carries each fault. The held-out draw was favourable: its slow-model factor was 4.1 (range 2.0 to 4.5) and its slow-input extra was 2.42 s (range 0.8 to 2.5), both near the strong end, and across the 48 development and sweep seeds every slow-model fault with a factor of 4.1 or more was found while all 11 slow-model misses had a factor of 3.41 or less. So 4 of 4 is the easy case for these detectors, and the 40-seed row is the fairer figure.
* **Run sizes differ:** the held-out run has 200 runs, each sweep seed 100.

Live subset: the same agent loop on real models, 20 runs per model, run 2026-12-17. The tools in these runs are made-up in-process functions that return in microseconds, so tool spans are short; what is real is the model side.

| Model (provider) | Model calls | Input tokens | Output tokens | Time to first chunk p50 / p95 | Call duration p50 / p95 | Run duration p50 / p95 | Run outcomes |
|---|---|---|---|---|---|---|---|
| `claude-haiku-5-5` (Anthropic API) | 46 | 50,877 | 7,362 | 0.590 s / 1.234 s | 1.008 s / 1.894 s | 2.54 s / 3.15 s | 20 success |
| `claude-sonnet-5-5` (Anthropic API) | 44 | 48,120 | 6,315 | 1.155 s / 2.222 s | 1.375 s / 2.867 s | 3.11 s / 6.00 s | 20 success |
| `gpt-oss:20b` (local Ollama server) | 76 | 32,246 | 6,372 | 0.143 s / 16.522 s | 0.817 s / 16.833 s | 4.89 s / 89.77 s | 20 success |

Source: `results/live/*/summary.json`. All 730 live spans passed the attribute-coverage check. The local server shared its GPUs and its loaded-model slots with other jobs, and the `gpt-oss:20b` row shows it: 7 of its 76 calls took more than 1 s to the first chunk, the worst 280 s, and that run's p95 is the same wait seen from the client. Their token counts were ordinary (for example 388 in, 67 out), so the time went before generation started, which fits queueing or a model reload on the server and not slow generation. A run of the same command earlier the same day, before a rename, had a time to first chunk p50 of 0.084 s and a call p50 of 0.428 s (its files were overwritten by this one). The row is kept as the run that wrote these files. Treat the local latencies as an example of what the attributes record, not as a benchmark.

## What this is

`agent-run-traces` turns an agent loop into one OpenTelemetry trace per run: a root span for the run, child spans for each model call, tool attempt, retry wait and guard decision, with the attribute names the OpenTelemetry GenAI semantic conventions define. Prompts and tool arguments are hashed and sized, not recorded, unless you switch content capture on. A second half reads the exported spans with DuckDB, answers the questions "which tool was slow and for which inputs", "which task burns tokens", "which runs looped", "what did retries cost" and "which model is slow to first chunk", and proposes faults, which a separate scorer checks against a file of injected faults the analysis never sees.

## Quick start

Python 3.11 or newer. The test suite was run on CPython 3.11.18, 3.12.3, 3.13.18 and 3.14.4. The result files were written with DuckDB 1.3.2; the tests and the demo also pass on DuckDB 2.0.1, where a quantile can differ in the last digit.

```bash
git clone https://github.com/plerity/agent-run-traces
cd agent-run-traces
python -m venv .venv && . .venv/bin/activate
pip install -e ".[analysis,test]"
pytest -q                       # offline: scripted fake models and recorded fixtures, no network
agent-run-traces demo --replay  # a few seconds, deterministic, no model and no service
```

`demo --replay` generates the seeded workload, replays it through the instrumented loop on a simulated clock, prints one run as a span tree, prints the slowest-tool-by-input-size query, then prints the blind-check score. Add `--pace 2` to pause two seconds between sections for a screen recording.

The other commands: `generate` (seeded workload and its truth file, to separate directories), `replay` (recorded scripts through the loop, to a file or an OTLP endpoint), `analyze`, `score`, `blind-check` (analyze, then score), `check-schema` (attribute coverage), `tree` and `waterfall` (one run as text or SVG), `overhead`, `sweep` (the blind check over many seeds, for example `agent-run-traces sweep --seeds 100-139 --runs 100`), and `live`.

Re-run the analysis on the spans from the held-out run, with only DuckDB and the files (no Collector, no service, no model):

```bash
agent-run-traces analyze --spans results/heldout/spans --out /tmp/analysis.json
agent-run-traces blind-check --spans results/heldout/spans --truth results/heldout/truth/ground_truth.json
agent-run-traces tree --spans results/heldout/spans --run run-0074
```

Instrument your own loop. This block is run by `tests/test_examples.py` and its output is checked against the text below it.

```python
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_run_traces import Instrumentor, RetryPolicy, ToolError, new_provider

exporter = InMemorySpanExporter()
provider = new_provider(exporter=exporter, batch=False)  # in real use: configure_tracing(), which exports OTLP/HTTP
inst = Instrumentor(provider.get_tracer("example"), agent_name="example-agent")

attempts = {"n": 0}


@inst.tool("lookup", size_of=lambda args: len(args["customer_id"]), retry=RetryPolicy(max_attempts=3, backoff_s=0.01))
def lookup(customer_id: str) -> dict:
    attempts["n"] += 1
    if attempts["n"] < 2:
        raise ToolError("upstream_unavailable", retriable=True)  # the message is never exported, only this type
    return {"plan": "basic"}


with inst.run(task_type="demo", run_id="run-1") as run:
    messages = [{"role": "user", "content": "What plan is customer-7 on?"}]
    with inst.model_call(model="example-model", provider="example", messages=messages, step=0) as call:
        call.first_chunk()
        call.finish(input_tokens=120, output_tokens=18, finish_reason="tool_calls", output={"tool": "lookup"})
    inst.record_guard("tool-allowlist", True, target="lookup")
    lookup("customer-7")
    run.set_outcome("success")

provider.shutdown()
for span in sorted(exporter.get_finished_spans(), key=lambda s: s.start_time):
    keep = {k: v for k, v in span.attributes.items() if k in ("error.type", "agent_run.retry.attempt", "agent_run.guard.decision")}
    print(f"{span.name:<34} {keep}")
```

```text
invoke_agent example-agent         {}
chat example-model                 {}
agent_run.guard tool-allowlist     {'agent_run.guard.decision': 'allowed'}
execute_tool lookup                {'agent_run.retry.attempt': 1, 'error.type': 'upstream_unavailable'}
agent_run.backoff                  {'agent_run.retry.attempt': 2}
execute_tool lookup                {'agent_run.retry.attempt': 2}
```

For the Anthropic SDK and for any OpenAI-compatible endpoint (a local Ollama server, vLLM, a hosted API), `agent_run_traces.adapters.anthropic.AnthropicModel` and `agent_run_traces.adapters.openai_compat.OpenAICompatModel` are model clients that stream the response, mark the first chunk, and close the span with the provider's token counts and stop reason. Pass them to `agent_run_traces.agent.run_agent`, or call `.complete(...)` from your own loop; they open their `chat` span under whatever span is current.

### Replay against a local Collector

The numbers above come from a real OpenTelemetry Collector (the `contrib` build, version 0.167.0, which has the file exporter) receiving OTLP/HTTP and writing spans to a file:

```bash
OTELCOL=/path/to/otelcol-contrib scripts/run_evaluation.sh        # held-out seed 4242, 200 runs
OTELCOL=/path/to/otelcol-contrib OTLP_HTTP_PORT=14318 scripts/with_collector.sh out \
    agent-run-traces replay --workload-dir results/heldout/workload --otlp-endpoint http://127.0.0.1:14318/v1/traces
```

`scripts/with_collector.sh` starts the Collector with `otelcol/config.yaml`, runs your command, stops the Collector and leaves `out/spans.jsonl`. If the port is already held by another listener, or the Collector does not start, it stops with exit status 1 and a message and does not run your command, so no spans go to a receiver that is not its own (a test holds the port with a dummy listener). `scripts/run_evaluation.sh` checks the Collector binary and the port first, builds the run in `results/heldout.new`, and replaces the shipped `results/heldout/` directory only when every step has succeeded; a refusal or a failure leaves the shipped results as they were (tests hold the port with a dummy listener and cause a later step to fail). The scripts need bash. `replay` gives every run in a workload trace and span ids from `--id-seed` (default 1), so two different seeds sent to one backend need different `--id-seed` values or their ids collide. The same file format is written by this library's own `OtlpJsonFileExporter` (the `--spans-out` option), so the analysis reads both; a test loads a file written by a real Collector (`tests/fixtures/collector_spans.jsonl.gz`) and checks it against the library's own output for the same runs.

### Run live

Keys are read from the environment by the provider SDKs and never printed or recorded.

```bash
pip install -e ".[anthropic,openai]"
ANTHROPIC_API_KEY=... agent-run-traces live --provider anthropic --model claude-haiku-5-5 --runs 20 --spans-out out/haiku.jsonl --out out/haiku.json
agent-run-traces live --provider openai-compat --provider-name ollama --base-url http://localhost:11434/v1 --model gpt-oss:20b --runs 20 --spans-out out/local.jsonl --out out/local.json
```

### Send to a hosted backend

`configure_tracing()` builds an OTLP/HTTP exporter that reads `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS` from the environment, so a hosted backend is one endpoint and one header. **That path was not run.** Only a local Collector was.

### Local trace viewer

`docker/compose.yaml` starts a Collector (file copy of the spans plus a forward) and a Jaeger container. **It was not started.** Docker was not usable on the machine this was built on (the daemon refused the user). The compose file parses (`docker compose config`), and both Collector configs pass `otelcol-contrib validate`, but nothing was run against Jaeger, so there are no screenshots from a trace viewer here. The two waterfalls in `docs/` are drawn by this repository's own renderer (`agent-run-traces waterfall`) from the held-out span files.

![A run where one tool call dominates](docs/waterfall_slow_run.svg)

`run-0074`: `resize_image` on a 2.5 MiB input takes 7.64 s of a 20.8 s run; the same tool takes about 0.3 s on small inputs.

![A looping run stopped by the guard](docs/waterfall_looping_run.svg)

`run-0000`: the same call is made four times with the same arguments (the digest of the arguments is identical), and the repeat-call guard blocks the fifth. Four tool calls take 16.2 s of the 29.2 s run, and the repeated call is the slow one (a 752 KiB input).

## What the queries say about the held-out run

The questions the analysis answers, with the held-out answers (`results/heldout/analysis.json`). All come from the span files with SQL in `src/agent_run_traces/analysis/sql/`.

| Question | Answer on the held-out run |
|---|---|
| Which tool is slowest at p95, and for which inputs? | `resize_image`: p95 6.71 s against a p50 of 0.29 s. The by-size query shows it: p50 0.26 s under 64 KiB, 6.05 s at 1 MiB and over (12 calls). `export_report` is second at p95 (2.51 s, p50 1.83 s) but is flat across input sizes (1.63 s to 1.87 s) |
| Which task type burns the most tokens per successful run? | `plan_trip`, 26,328 tokens per success. It is a large-prompt task by design, not a fault. `process_upload` is next at 8,104 per success, 1,204 above the 6,900 its successful runs use, which is the cost of its 3 looped runs |
| Which runs looped? | `run-0000`, `run-0040`, `run-0155`, all `process_upload` on prompt version `v2`, each making the same call four times before the guard blocked the fifth |
| What did retries cost? | `lookup_inventory`: 49 failed attempts, 41.1 s in failed attempts and backoff waits, 1.52 percent of all run time. `search_index` had 1 failed attempt (0.76 s) |
| Time to first chunk by model | `synth-mid-1` p50 2.15 s (445 calls); `synth-large-1` 0.76 s (122); `synth-small-1` 0.31 s (324) |

## Attribute names

Conventional names are from the OpenTelemetry GenAI semantic conventions, **release v0.1.0 (published 2026-11-21, status "Development")** of the `open-telemetry/semantic-conventions-genai` repository. That is where the GenAI conventions live now: the main `semantic-conventions` repository's `docs/gen-ai/` pages (checked at its v1.46.0, 2026-12-14) are stubs that point there. The names were read from that release's `docs/gen-ai/` and `docs/registry/attributes/gen-ai.md`, not written from memory. Because the status is Development, names can change; `tests/test_instrument.py` pins two of them (`gen_ai.provider.name` and `gen_ai.response.time_to_first_chunk`) so a rename shows up as a failing test.

Conventional names, with the values the release defines, except where the notes below say otherwise:

| Span | Name, kind | Conventional attributes set |
|---|---|---|
| Run | `invoke_agent {agent}`, INTERNAL | `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` (sums over the run's model calls), `error.type` and error status when the run does not succeed |
| Model call | `chat {model}`, CLIENT | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.request.stream`, `gen_ai.request.max_tokens`, `gen_ai.request.temperature`, `gen_ai.prompt.name`, `gen_ai.prompt.version`, `gen_ai.response.id`, `gen_ai.response.model`, `gen_ai.response.finish_reasons`, `gen_ai.response.time_to_first_chunk`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `server.address`, `server.port`, `error.type` |
| Tool attempt | `execute_tool {tool}`, INTERNAL | `gen_ai.operation.name`, `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.type`, `gen_ai.agent.name`, `error.type` |
| Opt-in content, only with capture on (names only, see below) | | `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` |

Four notes. **The four opt-in content attributes are not conformant with the release**: they carry the convention's names but not its value shapes. The release asks for structured values (the arguments and the result as objects, the messages in its role and parts schema), and with capture on this library writes a JSON string of its own neutral message form. The tool call id: `gen_ai.tool.call.id` is set only when the model or provider supplied one (the Anthropic adapter and the replay always do; the OpenAI-compatible adapter does when the server sends an id, and when it sends none the adapter makes one up to pair the messages and does not export it as the conventional id); a tool called without a supplied id gets an id made here under `agent_run.tool.call_id`, so a locally made value is never exported under the conventional name (tests cover the decorator and the id-less server). The convention measures **time to first chunk** (any text, reasoning or tool-call piece), not time to first token; the adapters count a reasoning chunk, so a thinking model's value is the time to the first thought. `gen_ai.usage.input_tokens` includes cached input tokens, as the release asks; the Anthropic adapter adds the cache-read and cache-write counts to the plain input count.

This library's own, under `agent_run.` (the release has no convention for them): `agent_run.run.id`, `.tool.call_id`, `.task.type`, `.run.outcome`, `.run.model_calls`, `.run.tool_calls`, `.run.retries`, `.run.guard_blocks`, `.step`, `.prompt.digest`, `.prompt.size_bytes`, `.completion.digest`, `.completion.size_bytes`, `.stream.chunk_count`, `.tool.args.digest`, `.tool.args.size_bytes`, `.tool.input.size_bytes`, `.tool.result.digest`, `.tool.result.size_bytes`, `.retry.attempt`, `.retry.max_attempts`, `.backoff.seconds`, `.guard.rule_id`, `.guard.decision`, `.guard.reason`, `.guard.target`. Span names without a convention: `agent_run.guard {rule}` and `agent_run.backoff`. Span events for streaming milestones: `agent_run.stream.first_chunk`, `agent_run.stream.tool_call_started`, `agent_run.stream.last_chunk`.

Retries: the release's span page (`docs/gen-ai/gen-ai-spans.md`) says "If a transient issue happened and the request was retried automatically, the corresponding span SHOULD cover the duration of the logical operation with all retries." A model call here follows that: one span, with any client-side attempts inside it. A retried tool call **departs from it on purpose**: it is one `execute_tool` span per attempt, sharing a call id, with an `agent_run.backoff` span between them, so the failed attempts and the waits show up in a waterfall and in the retry-cost query. A consumer that expects one span per logical tool call will see several. A search of the release's `gen-ai` pages for "retry" finds this rule and a note about the time-to-first-chunk measurement; no rule specific to tools. (The MCP page has one line about transport retries, which is not a tool-call rule.)

## Redaction

On by default. A span carries `agent_run.prompt.digest` and `.size_bytes` (and the same for the completion, the tool arguments and the tool result), never the text. Exception messages are never exported, only the error type. `Redactor(capture_content=True)` or `AGENT_RUN_TRACES_CAPTURE_CONTENT=1` writes the opt-in content attributes.

A digest is the first 16 hex characters of a SHA-256. A plain hash of a short or guessable argument can be reversed by trying candidates, so set `AGENT_RUN_TRACES_DIGEST_KEY` to use an HMAC under a secret instead. Equal digests still show "the same call was repeated", which is what the loop detector uses.

## The workload and how it is scored

`agent-run-traces generate --seed N` writes two things to two different directories: recorded run scripts (token counts, timings, tool calls, per-attempt latencies and errors, no labels) and `ground_truth.json`. About 200 runs of a small tool-using agent over five made-up task types and seven made-up tools. The seed decides where four faults go and how strong they are:

| Injected fault | What it does | Strength varies by seed |
|---|---|---|
| Slow for large inputs | one of two tools takes seconds extra when its input is over 512 KiB | extra seconds, 0.8 to 2.5 |
| Intermittent failure | one of two tools fails an attempt and is retried (three attempts, 0.25 s then 0.5 s backoff) | failure rate, 15 to 45 percent |
| Tool-call loop | prompt version `v2` makes one task type repeat its first tool call until the guard blocks the fifth | share of `v2` runs that loop, 35 to 85 percent |
| Slow to first chunk | one of three models has its time to first chunk multiplied | factor, 2.0 to 4.5 |

Four decoys are in every workload and should not be flagged: a tool that is slow at every input size, a tool that fails 3 percent of attempts, a task type with a large prompt by design, and a task type with one repeated call below the guard limit.

Replay (`replay`, `--replay`) plays the recorded scripts through the real agent loop, guard and instrumentation, on a simulated clock: timestamps come from the script and nothing sleeps. So all latencies are simulated, the instrumentation is real. The live subset above is the part that uses real model latency.

**How the blind check is kept blind.** The analysis (`src/agent_run_traces/analysis/`) takes a path to span files and nothing else. It does not import the workload, the scorer, the tracing or the instrumentation modules, and its source never names the truth file; tests check both by parsing the source (`tests/test_workload_and_analysis.py`). The truth file is written to a different directory from the spans, and only `scoring.py` opens it, after the analysis has returned its findings. A test also runs the analysis with the truth file's permissions set to 000. A further test strips the spans of everything but what a trace carries (the file name and directory, the resource attributes, the scope name, every run id) and expects the same findings. This is a structural separation inside one repository, written by one author (an AI coding assistant under one person's direction), and not a sandbox: it stops the analysis from reading the answer by accident or by shortcut, and it does not stop an author who knows the fault kinds from writing detectors for exactly those kinds. The detectors do exactly that. They know the four kinds and the generator's parameters (see below); they do not know which tool, task type or model carries a fault, and the seed moves those.

Scoring (`src/agent_run_traces/scoring.py`): a proposed fault matches an injected one when the kind and the subject (tool, task type or model) are both equal. Found is the number of injected faults matched; missed is the rest; a false alarm is any proposed fault that matches none.

| Metric | How measured | Pass bar |
|---|---|---|
| Fault recovery | found, missed, false alarms against the truth file | reported |
| Attribute coverage | every exported span carries every attribute its kind requires (`analysis/schema.py`); an errored span owes `error.type` instead of the result attributes | 100% in the test suite and reported for the held-out run |
| Overhead | wall time per run and bytes per run, instrumentation off against on (`overhead.py`); latencies are simulated and not slept, so the difference is the whole cost of the instrumentation | reported |
| Redaction | the canary test | must pass |
| Live subset | 20 runs per model on real endpoints | reported |

### What was and was not seen during development

* Development seeds 11 to 18 (100 runs each) were looked at throughout. The detectors' thresholds (listed at the top of `analysis/detect.py`) were written before any run, looked at on these seeds, and not edited afterwards. They were chosen with the generator's parameters in view: the loop threshold (4 identical calls) equals the guard's repeat limit, the model-comparison rule needs 3 models and the workload has 3, and the two minimum-seconds floors (0.75 s and 0.8 s) sit just under the smallest fault strengths. So they fit this workload, and they would need setting again for another. Three other things were changed after looking at development seeds: a pooled "256 KiB and above" size bucket was added to the by-size query, one tool was added to a second task type so that every size-dependent tool had enough large calls, and the fault strengths were made to vary by seed (the first version used one strong value for each, and every fault was found).
* The demo's default seed, 2026, was run and read once while building the demo. It was not used to change anything.
* The held-out seed, 4242, was first run by `scripts/run_evaluation.sh` once the detectors and the workload were as released: 4 of 4 found, 0 false alarms. After that first run only things that cannot change what is found were changed: the SQL lambda syntax (DuckDB 2 rejects the old arrow form), a tie-break in the order of query output rows, the renderer, test strings, and one task type's label (it is now `condense_doc`; a label, not a behaviour). The whole evaluation was then run again; the proposed faults and the score are byte-identical to the first run's, and the tables above are from that second run. No threshold, detector or workload parameter was changed after any held-out result. The tree holds no history that proves this, and the shipped `results/heldout/run_info.json` has no code hash; `scripts/run_evaluation.sh` now writes one (a sha256 over the analysis code, its SQL and the workload definition) so a later run can be compared with it. Recompute it with `scripts/code_hash.sh`, which fixes the locale to `C` so the value is the same on every machine (a test checks it under three locales). The hash is not in the shipped `run_info.json`, so no value was recorded under another locale.
* After an independent review, the following changed and the recorded results did not: a run nested under an application span is now counted as a run (the `runs` view no longer requires a root span), a trace that holds more than one run is reported as "not analysed" and left out of run-level queries, a tool called without a model-supplied id is exported under `agent_run.tool.call_id` and not under `gen_ai.tool.call.id`, `check-schema` no longer counts application spans against coverage, and empty, corrupt or unmatched input (including errors from the database engine) now ends in a one-line error and status 2. None of these changes how the recorded runs replay or what the recorded analysis finds. `tests/test_review_fixes.py` re-runs the analysis on the shipped spans and compares it with the shipped findings and score, and regenerates six sweep seeds (three of them sit next to a threshold) and compares their rows with the recorded sweep, so a changed threshold or detector that moves a recorded figure fails the suite. A change that moves none of the recorded figures (for example the loop detector's minimum of 3 runs) is not caught.
* Seeds 100 to 139 were run after the held-out result. The analysis was not changed after them. Their misses are reported, not fixed.

## Failure analysis

On the held-out seed every fault was found and nothing was falsely flagged, so there are no held-out misses to read. The cases below are the misses on seeds 100 to 139, read from the span files of those runs (`results/sweep_seeds_100_139.json` lists them, and `agent-run-traces sweep --seeds 100-139` reproduces them).

**Slow model, 10 of the 40 seeds' slow-model faults missed.** The detector compares each model's p50 time to first chunk with the median of the models' p50s and flags a model 1.5 times or more above it, and at least 0.8 s. In every miss the slow model was the small tier (8 seeds) or the mid tier (2 seeds), with a slowdown factor of 2.0 to 3.4. Its p50 came out between 0.64 s and 1.22 s, which is 0.88 to 1.49 times the large tier's normal p50 (0.72 to 0.84 s), under the 1.5 bar. From the spans alone, a small model slowed 2.2 times looks the same as a large model that is slow by nature, because the data holds no per-model baseline to compare against. Seed 106 is typical: small 0.777 s, large 0.747 s, mid 0.478 s. Seed 115 missed by a hair: small 1.129 s against a reference of 0.758 s is 1.49 times. A slowdown this size would be easy to see against a model's own history and cannot be told from tier against its peers. This is a limit of the method, not an accident of seed, and it was not tuned away.

**Slow for large inputs, 1 miss (seed 105).** `resize_image` was slow, but only 2 of its 36 calls had inputs over 1 MiB (p50 5.18 s against 0.27 s for small inputs). The detector requires 5 calls in a size bucket before it will call a slowdown (the pooled bucket held 3). Evidence existed in the spans; the rule declined to act on three points. Lowering the bar to 3 would have found it and would also flag chance on small samples, so the bar was left as it was.

**Tool loop, 2 misses (seeds 109, 112).** In seed 112 no run looped at all (the injected loop probability was 0.39 for `v2` runs of that task type, and none of them looped), so there was nothing in the spans to find. In seed 109 one run looped; the detector needs 3 looped runs. The fault was injected and was close to invisible in the data.

**Intermittent failure, 1 miss (seed 127).** `lookup_inventory` failed 11.6 percent of 43 attempts (injected rate 17.6 percent, the sample came out low), over the 10 percent bar, but only 4 calls recovered on a retry and the detector requires 5.

**The held-out loop finding was thin.** The held-out `tool_loop` finding for `process_upload` rests on 3 looped runs out of 29, exactly the detector's minimum. It was right, but with one fewer looped run it would have been a miss like seed 109.

**False alarms: none in 49 seeds (the held-out seed plus 40 plus 8 development seeds).** None of the decoys was flagged (the heavy-prompt task has no detector; the token query ranks it first, which is a correct answer to that question and not a fault). That includes the tool that is slow at every input size: it ranks second on p95 latency in the held-out run (`export_report`, p50 1.8 s), and the by-size query shows it is flat across input sizes.

## What this does not do

* It is not an agent framework and not a replacement for a vendor's SDK instrumentation. It shows what the spans should carry and how to analyse them.
* The faults are injected, so finding them is easier than in a real system. Their strength is tuned to be visible, the decoys are few, and the four detector kinds were chosen by the same author (an AI coding assistant under one person's direction) who chose the four fault kinds, with the generator's parameters in view. The held-out seed drew the same four kinds as the development seeds and, for the slow-model and slow-input faults, strengths near the strong end of their ranges, which favours the detectors. The diagnosis reads only span files, but its thresholds fit this workload. The blind check measures the analysis, not production debugging, and a score here says little about a real system.
* The analysis assumes a layout: one agent run per trace, the run being an `invoke_agent` span that carries `agent_run.run.id` (it may sit under an application span such as an HTTP request), with the model, tool, guard and backoff spans below it. A trace that holds more than one run (a batch job wrapped in one application span, say) is reported as "more than one run in this trace: not analysed" and left out of every run-level query and of the loop detector, because counting repeated calls per trace would read thirty ordinary runs as one run looping thirty times; the tool-level queries (latency, failures, time to first chunk) still use its spans. Spans it does not recognise (application spans) are ignored by the coverage check. A tool that legitimately gets slower with larger input will be reported as `slow_large_input`: the workload has a decoy for a tool that is slow at every size, and none for one that scales with size.
* All latencies in the replayed workload are simulated. Overhead is measured with no model call time and no real I/O in the loop, so it is the instrumentation's cost alone, in one process, on one machine, one Python version, single-threaded.
* The live subset is small (20 runs per model), uses in-process fake tools, and every run succeeded, so it exercises the model-side attributes and nothing about failure.
* No hosted backend was run. No trace viewer was run: Docker was not usable on the build machine, so the compose file is untested.
* The Anthropic and OpenAI-compatible adapters are tested with fake clients offline and were run live only on the models in the table above. Streaming only; no async, no batching of model calls.
* GenAI conventions are in "Development" status. Names may change in a later release.
* The time-to-first-chunk fault detector needs at least three models and cannot tell a slow tier from a slow-by-nature model (see above).

## How this was written

This code was written with AI coding assistants (Claude Code) on the author's own agent platform, under a
person's direction. The agents ran the evaluation with the commands in this README, and the figures above are
copied from the files those commands wrote. Before release, separate AI review passes read the files (every
authored file in full; generated data by script and by sample), and a person approved the release.

## Licence

Apache-2.0. See `LICENSE` and `NOTICE`.
