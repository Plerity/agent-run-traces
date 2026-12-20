"""Attribute coverage: does every exported span carry every attribute it must?

`REQUIRED` lists, per kind of span, the attributes that must be present. An
errored span owes `error.type` and is excused from the result and usage
attributes it could not have produced. `check_coverage` reads the exported
files through DuckDB, so it checks what a backend would receive.
"""

from __future__ import annotations

from typing import Any

from .. import conventions as C
from .store import SpanStore

REQUIRED: dict[str, tuple[str, ...]] = {
    "invoke_agent": (
        C.OPERATION_NAME, C.AGENT_NAME, C.TASK_TYPE, C.RUN_ID, C.RUN_OUTCOME, C.USAGE_INPUT_TOKENS,
        C.USAGE_OUTPUT_TOKENS, C.RUN_MODEL_CALLS, C.RUN_TOOL_CALLS, C.RUN_RETRIES, C.RUN_GUARD_BLOCKS,
    ),
    "chat": (
        C.OPERATION_NAME, C.PROVIDER_NAME, C.REQUEST_MODEL, C.REQUEST_STREAM, C.USAGE_INPUT_TOKENS,
        C.USAGE_OUTPUT_TOKENS, C.RESPONSE_FINISH_REASONS, C.PROMPT_DIGEST, C.PROMPT_SIZE, C.COMPLETION_DIGEST,
        C.COMPLETION_SIZE,
    ),
    "execute_tool": (
        C.OPERATION_NAME, C.TOOL_NAME, C.TOOL_TYPE, C.ARGS_DIGEST, C.ARGS_SIZE, C.RETRY_ATTEMPT,
        C.RESULT_SIZE, C.RESULT_DIGEST,
    ),
    "guard": (C.GUARD_RULE_ID, C.GUARD_DECISION, C.GUARD_TARGET),
    "backoff": (C.BACKOFF_SECONDS, C.RETRY_ATTEMPT),
}
# What a span that ended in an error must carry instead.
REQUIRED_ON_ERROR: dict[str, tuple[str, ...]] = {
    "invoke_agent": (C.OPERATION_NAME, C.AGENT_NAME, C.TASK_TYPE, C.RUN_ID, C.RUN_OUTCOME, C.ERROR_TYPE),
    "chat": (C.OPERATION_NAME, C.PROVIDER_NAME, C.REQUEST_MODEL, C.ERROR_TYPE),
    "execute_tool": (C.OPERATION_NAME, C.TOOL_NAME, C.TOOL_TYPE, C.ARGS_DIGEST, C.ARGS_SIZE, C.RETRY_ATTEMPT, C.ERROR_TYPE),
}
# One of these must be present: the id the model supplied, or the id made locally when it supplied none.
ANY_OF: dict[str, tuple[tuple[str, ...], ...]] = {"execute_tool": ((C.TOOL_CALL_ID, C.TOOL_LOCAL_CALL_ID),)}
# A streaming model call that finished must also report time to first chunk.
STREAM_EXTRA = (C.RESPONSE_TTFC,)

_SQL = """
SELECT op, status, attrs['gen_ai.request.stream'] AS stream, name, map_keys(attrs) AS keys
FROM spans
"""


def check_coverage(store: SpanStore) -> dict[str, Any]:
    total = 0
    complete = 0
    unknown = 0
    by_op: dict[str, dict[str, int]] = {}
    violations: list[dict[str, Any]] = []
    for op, status, stream, name, keys in store.con.execute(_SQL).fetchall():
        if op not in REQUIRED:
            unknown += 1  # an application span (an HTTP request, a job): not this library's to judge
            continue
        total += 1
        bucket = by_op.setdefault(op, {"spans": 0, "complete": 0})
        bucket["spans"] += 1
        have = set(keys)
        errored = status == "ERROR" and C.ERROR_TYPE in have and op in REQUIRED_ON_ERROR
        need = REQUIRED_ON_ERROR[op] if errored else REQUIRED[op]
        if op == "chat" and not errored and stream == "true":
            need = need + STREAM_EXTRA
        missing = [k for k in need if k not in have]
        for alternatives in ANY_OF.get(op, ()):
            if not any(k in have for k in alternatives):
                missing.append(" or ".join(alternatives))
        if missing:
            if len(violations) < 50:
                violations.append({"span": name, "missing": missing})
        else:
            complete += 1
            bucket["complete"] += 1
    return {
        "spans": total, "complete": complete, "unrecognised": unknown,
        "coverage": (complete / total) if total else 0.0, "by_kind": by_op, "violations": violations,
    }
