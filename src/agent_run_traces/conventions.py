"""Attribute and span names.

Conventional names come from the OpenTelemetry GenAI semantic conventions,
release v0.1.0 (open-telemetry/semantic-conventions-genai, published
2026-11-21, status "Development"). The names below were read from that release's
`docs/gen-ai/*.md` and `docs/registry/attributes/gen-ai.md`, not written from
memory. Every name outside the `gen_ai.` / `error.` / `server.` families is this
library's own and lives under the `agent_run.` namespace.
"""

from __future__ import annotations

SEMCONV_NAME = "OpenTelemetry GenAI semantic conventions"
SEMCONV_VERSION = "v0.1.0"
SEMCONV_RELEASED = "2026-11-21"

# --- conventional (GenAI semantic conventions) -------------------------------
OPERATION_NAME = "gen_ai.operation.name"
PROVIDER_NAME = "gen_ai.provider.name"
AGENT_NAME = "gen_ai.agent.name"
AGENT_VERSION = "gen_ai.agent.version"
REQUEST_MODEL = "gen_ai.request.model"
REQUEST_STREAM = "gen_ai.request.stream"
REQUEST_MAX_TOKENS = "gen_ai.request.max_tokens"
REQUEST_TEMPERATURE = "gen_ai.request.temperature"
RESPONSE_MODEL = "gen_ai.response.model"
RESPONSE_ID = "gen_ai.response.id"
RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons"
RESPONSE_TTFC = "gen_ai.response.time_to_first_chunk"
USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
PROMPT_NAME = "gen_ai.prompt.name"
PROMPT_VERSION = "gen_ai.prompt.version"
TOOL_NAME = "gen_ai.tool.name"
TOOL_CALL_ID = "gen_ai.tool.call.id"
TOOL_TYPE = "gen_ai.tool.type"
# Opt-in content attributes: written only when content capture is switched on.
INPUT_MESSAGES = "gen_ai.input.messages"
OUTPUT_MESSAGES = "gen_ai.output.messages"
TOOL_CALL_ARGUMENTS = "gen_ai.tool.call.arguments"
TOOL_CALL_RESULT = "gen_ai.tool.call.result"
ERROR_TYPE = "error.type"
SERVER_ADDRESS = "server.address"
SERVER_PORT = "server.port"

# operation names (well-known values from the registry)
OP_INVOKE_AGENT = "invoke_agent"
OP_CHAT = "chat"
OP_EXECUTE_TOOL = "execute_tool"

# --- this library's own attributes (namespace `agent_run.`) -------------------
RUN_ID = "agent_run.run.id"
TASK_TYPE = "agent_run.task.type"
RUN_OUTCOME = "agent_run.run.outcome"
RUN_MODEL_CALLS = "agent_run.run.model_calls"
RUN_TOOL_CALLS = "agent_run.run.tool_calls"
RUN_RETRIES = "agent_run.run.retries"
RUN_GUARD_BLOCKS = "agent_run.run.guard_blocks"
STEP = "agent_run.step"
PROMPT_DIGEST = "agent_run.prompt.digest"
PROMPT_SIZE = "agent_run.prompt.size_bytes"
COMPLETION_DIGEST = "agent_run.completion.digest"
COMPLETION_SIZE = "agent_run.completion.size_bytes"
STREAM_CHUNKS = "agent_run.stream.chunk_count"
ARGS_DIGEST = "agent_run.tool.args.digest"
ARGS_SIZE = "agent_run.tool.args.size_bytes"
INPUT_SIZE = "agent_run.tool.input.size_bytes"
RESULT_DIGEST = "agent_run.tool.result.digest"
RESULT_SIZE = "agent_run.tool.result.size_bytes"
TOOL_LOCAL_CALL_ID = "agent_run.tool.call_id"  # a call id made here, when the model or provider supplied none
RETRY_ATTEMPT = "agent_run.retry.attempt"
RETRY_MAX_ATTEMPTS = "agent_run.retry.max_attempts"
BACKOFF_SECONDS = "agent_run.backoff.seconds"
GUARD_RULE_ID = "agent_run.guard.rule_id"
GUARD_DECISION = "agent_run.guard.decision"
GUARD_REASON = "agent_run.guard.reason"
GUARD_TARGET = "agent_run.guard.target"

# span names that are not covered by a GenAI convention
SPAN_BACKOFF = "agent_run.backoff"
SPAN_GUARD_PREFIX = "agent_run.guard "

# span event names (streaming milestones)
EVENT_FIRST_CHUNK = "agent_run.stream.first_chunk"
EVENT_LAST_CHUNK = "agent_run.stream.last_chunk"
EVENT_TOOL_CALL_STARTED = "agent_run.stream.tool_call_started"

CONVENTIONAL_ATTRIBUTES = frozenset(
    {
        OPERATION_NAME, PROVIDER_NAME, AGENT_NAME, AGENT_VERSION, REQUEST_MODEL, REQUEST_STREAM,
        REQUEST_MAX_TOKENS, REQUEST_TEMPERATURE, RESPONSE_MODEL, RESPONSE_ID, RESPONSE_FINISH_REASONS,
        RESPONSE_TTFC, USAGE_INPUT_TOKENS, USAGE_OUTPUT_TOKENS, PROMPT_NAME, PROMPT_VERSION, TOOL_NAME,
        TOOL_CALL_ID, TOOL_TYPE, INPUT_MESSAGES, OUTPUT_MESSAGES, TOOL_CALL_ARGUMENTS, TOOL_CALL_RESULT,
        ERROR_TYPE, SERVER_ADDRESS, SERVER_PORT,
    }
)
