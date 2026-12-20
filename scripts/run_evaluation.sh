#!/usr/bin/env bash
# The held-out evaluation, end to end, through a real local OpenTelemetry Collector.
#
#   OTELCOL=/path/to/otelcol-contrib scripts/run_evaluation.sh [seed] [runs]
#
# 1. generate a seeded workload; the recorded scripts and the ground truth go to
#    different directories
# 2. replay it through the instrumented loop, exporting OTLP/HTTP to the Collector,
#    which writes the spans to a file
# 3. analyse the span file alone (DuckDB), score the proposed faults against the truth,
#    check attribute coverage
# 4. time the same workload with instrumentation off and on (a second Collector run)
#
# The results land under results/heldout/, replacing the shipped directory, but only when every
# step has succeeded: the run is written to results/heldout.new first and moved into place at the
# end, and a refusal or a failure leaves the shipped results as they were. Set AGENT_RUN_TRACES to
# the command that runs the CLI (default: agent-run-traces) and OTLP_HTTP_PORT if 4318 is taken.
set -euo pipefail
: "${OTELCOL:?set OTELCOL to the path of an otelcol-contrib binary}"
seed="${1:-4242}"
runs="${2:-200}"
here="$(cd "$(dirname "$0")/.." && pwd)"
cli=${AGENT_RUN_TRACES:-agent-run-traces}
port="${OTLP_HTTP_PORT:-4318}"
endpoint="http://127.0.0.1:${port}/v1/traces"
final="$here/results/heldout"
out="$here/results/heldout.new"

# Every check that can refuse comes before anything is written.
if [ ! -x "$OTELCOL" ]; then
  echo "OTELCOL is not an executable file: $OTELCOL. Nothing was changed." >&2
  exit 1
fi
if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
  echo "port $port on 127.0.0.1 already accepts connections: another receiver holds it. Nothing was changed. Set OTLP_HTTP_PORT to a free port." >&2
  exit 1
fi

rm -rf "$out"
trap 'rm -rf "$out"' ERR INT TERM  # a failed run leaves the shipped results alone and no half-written folder behind
$cli generate --seed "$seed" --runs "$runs" --workload-dir "$out/workload" --truth-dir "$out/truth"

mkdir -p "$out/spans"
"$here/scripts/with_collector.sh" "$out/spans" $cli replay --workload-dir "$out/workload" --otlp-endpoint "$endpoint"
rm -f "$out/spans/collector.log"

$cli analyze --spans "$out/spans" --out "$out/analysis.json"
$cli blind-check --spans "$out/spans" --truth "$out/truth/ground_truth.json" --out "$out/blind_check.json"
$cli check-schema --spans "$out/spans" --out "$out/schema_coverage.json"

scratch="$(mktemp -d)"
"$here/scripts/with_collector.sh" "$scratch" $cli overhead --workload-dir "$out/workload" --otlp-endpoint "$endpoint" --out "$out/overhead.json"
rm -rf "$scratch"

gzip -9 "$out/spans/spans.jsonl"
code_sha="$("$here/scripts/code_hash.sh")"  # see scripts/code_hash.sh; the locale is fixed there
printf '{\n  "run_date_utc": "%s",\n  "seed": %s,\n  "runs": %s,\n  "collector": "%s",\n  "code_sha256": "%s"\n}\n' \
  "$(date -u +%Y-%m-%d)" "$seed" "$runs" "$("$OTELCOL" --version)" "$code_sha" >"$out/run_info.json"

trap - ERR INT TERM
rm -rf "$final"
mv "$out" "$final"
echo "results written to $final"
