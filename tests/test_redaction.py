"""Redaction is on by default: no raw prompt, completion, tool argument, tool result or
exception message reaches an exported span, and the switch that turns content on is read."""

from __future__ import annotations

import json

import pytest

from agent_run_traces.agent import GuardPolicy, ModelResponse, Task, ToolRequest, run_agent
from agent_run_traces.instrument import RetryPolicy, ToolError
from agent_run_traces.redaction import Redactor
from agent_run_traces.tracing import OtlpJsonFileExporter, new_provider, spans_to_otlp_json

CANARIES = {
    "prompt": "CANARY-PROMPT-confidential-customer-text",
    "arg": "CANARY-ARG-account-number",
    "result": "CANARY-RESULT-payload",
    "completion": "CANARY-COMPLETION-answer",
    "exc": "CANARY-EXC-secret-in-message",
}


class CanaryModel:
    """Asks for one tool call, then answers; every string it touches carries a canary."""

    def __init__(self, inst):
        self.inst = inst
        self.n = 0

    def complete(self, messages, tools, *, step):
        self.n += 1
        with self.inst.model_call(model="m", provider="synthetic", messages=messages, step=step) as call:
            call.first_chunk()
            if self.n == 1:
                req = ToolRequest("c1", "lookup", {"customer": CANARIES["arg"]})
                call.finish(input_tokens=5, output_tokens=2, finish_reason="tool_calls", output={"tool": req.arguments})
                return ModelResponse(None, [req], "tool_calls")
            call.finish(input_tokens=9, output_tokens=3, finish_reason="stop", output=CANARIES["completion"])
            return ModelResponse(CANARIES["completion"], [], "stop")


def _run(traced, *, fail: bool):
    inst = traced.inst

    @inst.tool("lookup", size_of=lambda a: len(a["customer"]), retry=RetryPolicy(max_attempts=2, backoff_s=0.1))
    def lookup(customer: str):
        if fail:
            raise ToolError("upstream_unavailable", message=CANARIES["exc"], retriable=True)
        return {"note": CANARIES["result"]}

    task = Task("r1", "demo", prompt=CANARIES["prompt"])
    return run_agent(inst, CanaryModel(inst), {"lookup": lookup}, task, policy=GuardPolicy(["lookup"]))


def _everything(traced) -> str:
    """All exported content: attributes, events, status, resource, names, as the OTLP/JSON a backend receives."""
    return json.dumps(spans_to_otlp_json(traced.spans))


@pytest.mark.parametrize("fail", [False, True])
def test_no_raw_content_reaches_an_exported_span_by_default(traced, fail):
    _run(traced, fail=fail)
    assert traced.spans, "the run exported nothing"
    blob = _everything(traced)
    for label, canary in CANARIES.items():
        assert canary not in blob, f"raw {label} leaked into an exported span"


def test_digests_and_sizes_are_recorded_instead(traced):
    _run(traced, fail=False)
    tool = traced.by_op("execute_tool")[0]
    assert len(tool.attributes["agent_run.tool.args.digest"]) == 16
    assert tool.attributes["agent_run.tool.args.size_bytes"] > 0
    assert tool.attributes["agent_run.tool.result.size_bytes"] > 0
    chat = traced.by_op("chat")[0]
    assert chat.attributes["agent_run.prompt.size_bytes"] > 0
    assert "gen_ai.input.messages" not in chat.attributes
    assert "gen_ai.tool.call.arguments" not in tool.attributes


def test_capture_switch_is_read(traced_capture):
    _run(traced_capture, fail=False)
    blob = _everything(traced_capture)
    assert CANARIES["arg"] in blob and CANARIES["prompt"] in blob and CANARIES["result"] in blob
    assert "gen_ai.tool.call.arguments" in blob and "gen_ai.input.messages" in blob


def test_exception_message_never_exported_even_with_capture_on(traced_capture):
    _run(traced_capture, fail=True)
    assert CANARIES["exc"] not in _everything(traced_capture)


def test_environment_variable_turns_capture_on(monkeypatch):
    monkeypatch.setenv("AGENT_RUN_TRACES_CAPTURE_CONTENT", "1")
    assert Redactor().capture_content is True
    monkeypatch.delenv("AGENT_RUN_TRACES_CAPTURE_CONTENT")
    assert Redactor().capture_content is False


def test_keyed_digest_differs_from_plain_and_is_stable():
    plain, keyed = Redactor(digest_key=None), Redactor(digest_key="k1")
    assert plain.digest("x") != keyed.digest("x")
    assert keyed.digest("x") == Redactor(digest_key="k1").digest("x")
    assert keyed.digest("x") != Redactor(digest_key="k2").digest("x")


def test_default_file_export_has_no_canary(tmp_path):
    from agent_run_traces.clock import VirtualClock
    from agent_run_traces.instrument import Instrumentor

    path = tmp_path / "spans.jsonl"
    provider = new_provider(exporter=OtlpJsonFileExporter(path), batch=False)
    inst = Instrumentor(provider.get_tracer("t"), clock=VirtualClock(1_800_000_000_000_000_000))

    @inst.tool("lookup")
    def lookup(customer: str):
        return CANARIES["result"]

    with inst.run(task_type="demo", run_id="r"):
        lookup(CANARIES["arg"])
    provider.shutdown()
    text = path.read_text()
    assert text and CANARIES["arg"] not in text and CANARIES["result"] not in text
