#!/usr/bin/env bash
# One sha256 over the analysis code, its SQL and the workload definition, so two evaluation runs can be
# compared: if the hash differs, the detectors or the generator changed between them.
#
#   scripts/code_hash.sh
#
# The locale is fixed to C so the same files give the same hash on every machine. The value is the
# sha256 of the sorted per-file `sha256sum` lines of analysis/*.py, analysis/sql/*.sql,
# workload/spec.py and workload/generate.py (paths relative to src/agent_run_traces).
set -euo pipefail
export LC_ALL=C
here="$(cd "$(dirname "$0")/.." && pwd)"
cd "$here/src/agent_run_traces"
sha256sum analysis/*.py analysis/sql/*.sql workload/spec.py workload/generate.py | sort -k2 | sha256sum | cut -d' ' -f1
