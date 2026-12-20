#!/usr/bin/env bash
# Run a command while a local OpenTelemetry Collector writes the spans it receives to files.
#
#   OTELCOL=/path/to/otelcol-contrib scripts/with_collector.sh <output-dir> <command> [args...]
#
# The command exports to http://127.0.0.1:${OTLP_HTTP_PORT:-4318}/v1/traces. The Collector is stopped
# with SIGTERM when the command ends, which flushes the file. Spans land in <output-dir>/spans.jsonl.
#
# The command is never run unless this script's own Collector is up. If something already listens on
# the port (another receiver, an earlier Collector) the script stops with exit status 1 before
# starting anything, so no spans reach a listener that is not this script's. Set OTLP_HTTP_PORT to
# use another port.
set -euo pipefail
: "${OTELCOL:?set OTELCOL to the path of an otelcol-contrib binary}"
out="${1:?usage: with_collector.sh <output-dir> <command> [args...]}"
shift
port="${OTLP_HTTP_PORT:-4318}"

listening() { (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; }

if listening; then
  echo "port $port on 127.0.0.1 already accepts connections: another receiver holds it. Nothing was started and the command was not run. Set OTLP_HTTP_PORT to a free port." >&2
  exit 1
fi

mkdir -p "$out"
rm -f "$out/spans.jsonl"
here="$(cd "$(dirname "$0")/.." && pwd)"
SPANS_DIR="$out" OTLP_HTTP_PORT="$port" "$OTELCOL" --config "$here/otelcol/config.yaml" >"$out/collector.log" 2>&1 &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT

ready=0
for _ in $(seq 1 100); do
  kill -0 "$pid" 2>/dev/null || break
  if listening; then ready=1; break; fi
  sleep 0.1
done
sleep 0.5  # a Collector that cannot bind its port exits within this time
if [ "$ready" != 1 ] || ! kill -0 "$pid" 2>/dev/null; then
  echo "the Collector did not start; the command was not run. Last log lines:" >&2
  tail -n 3 "$out/collector.log" >&2
  exit 1
fi

"$@"
sleep 2
