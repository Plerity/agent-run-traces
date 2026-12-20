"""The two SDK adapters, driven by fake clients (no network)."""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from agent_run_traces import conventions as C
from agent_run_traces.adapters.anthropic import AnthropicModel, to_anthropic_messages
from agent_run_traces.adapters.openai_compat import OpenAICompatModel, to_openai_messages
from agent_run_traces.agent import GuardPolicy, Task, run_agent

TOOLS = [{"name": "lookup", "description": "d", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}]


class FakeStream:
    def __init__(self, clock, steps, final):
        self.clock, self.steps, self.final = clock, steps, final

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for delay, event in self.steps:
            self.clock.sleep(delay)
            yield event

    def get_final_message(self):
        return self.final


def _anthropic_client(clock, script):
    """`script` is a list of (steps, final) pairs, one per call."""
    calls = []

    class Messages:
        def stream(self, **kwargs):
            calls.append(kwargs)
            steps, final = script[len(calls) - 1]
            return FakeStream(clock, steps, final)

    return NS(messages=Messages(), base_url="https://api.example.test/"), calls


def _final(content, stop, usage):
    return NS(content=content, stop_reason=stop, id="msg_1", model="claude-test-resolved", usage=NS(**usage))


def test_anthropic_adapter_records_ttft_tokens_and_stop_reason(traced):
    inst, clock = traced.inst, traced.clock
    tool_call = [
        (0.4, NS(type="content_block_start", content_block=NS(type="tool_use", name="lookup"))),
        (0.1, NS(type="content_block_delta", delta=NS(partial_json='{"q": "x"}'))),
    ]
    answer = [(0.7, NS(type="content_block_delta", delta=NS(text="done")))]
    client, calls = _anthropic_client(clock, [
        (tool_call, _final([NS(type="tool_use", id="tu_1", name="lookup", input={"q": "x"})], "tool_use",
                           {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2})),
        (answer, _final([NS(type="text", text="done")], "end_turn", {"input_tokens": 20, "output_tokens": 2})),
    ])
    model = AnthropicModel(inst, client, "claude-test", max_tokens=64)

    @inst.tool("lookup")
    def lookup(q: str):
        return {"hit": q}

    outcome = run_agent(inst, model, {"lookup": lookup}, Task("r1", "demo", "find x"), tool_defs=TOOLS)
    assert outcome == "success"
    chats = sorted(traced.by_op("chat"), key=lambda s: s.start_time)
    assert [c.attributes[C.RESPONSE_TTFC] for c in chats] == [pytest.approx(0.4), pytest.approx(0.7)]
    assert chats[0].attributes[C.USAGE_INPUT_TOKENS] == 15  # input plus cache read plus cache write
    assert chats[0].attributes[C.USAGE_OUTPUT_TOKENS] == 5
    assert list(chats[0].attributes[C.RESPONSE_FINISH_REASONS]) == ["tool_use"]
    assert chats[0].attributes[C.PROVIDER_NAME] == "anthropic"
    assert chats[0].attributes[C.RESPONSE_MODEL] == "claude-test-resolved"
    assert [e.name for e in chats[0].events][:2] == [C.EVENT_FIRST_CHUNK, C.EVENT_TOOL_CALL_STARTED]
    assert calls[0]["tools"][0]["input_schema"] == TOOLS[0]["parameters"]
    root = next(s for s in traced.spans if s.parent is None)
    assert root.attributes[C.USAGE_INPUT_TOKENS] == 35


def test_anthropic_message_conversion_groups_tool_results():
    system, msgs = to_anthropic_messages([
        {"role": "system", "content": "sys"}, {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "name": "t", "arguments": {"x": 1}}, {"id": "b", "name": "t", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "a", "content": "ra"}, {"role": "tool", "tool_call_id": "b", "content": "rb"},
    ])
    assert system == "sys"
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in msgs[2]["content"]] == ["a", "b"]
    assert msgs[1]["content"][0] == {"type": "tool_use", "id": "a", "name": "t", "input": {"x": 1}}


def _chunk(content=None, reasoning=None, tool_calls=None, finish=None, usage=None, choices=True):
    delta = NS(content=content, tool_calls=tool_calls, model_extra={"reasoning": reasoning} if reasoning else {})
    return NS(id="cmpl_1", model="local-test", usage=usage, choices=[NS(delta=delta, finish_reason=finish)] if choices else [])


def _tc(index, id=None, name=None, args=None):
    return NS(index=index, id=id, function=NS(name=name, arguments=args))


def _openai_client(clock, rounds):
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            for delay, chunk in rounds[len(calls) - 1]:
                clock.sleep(delay)
                yield chunk

    return NS(chat=NS(completions=Completions()), base_url="http://localhost:11434/v1/"), calls


def test_openai_adapter_counts_reasoning_as_the_first_chunk_and_reads_usage(traced):
    inst, clock = traced.inst, traced.clock
    client, calls = _openai_client(clock, [
        [(1.5, _chunk(reasoning="thinking")),
         (0.2, _chunk(tool_calls=[_tc(0, "call_1", "lookup", "")])),
         (0.1, _chunk(tool_calls=[_tc(0, None, None, '{"q": "x"}')])),
         (0.0, _chunk(finish="tool_calls")),
         (0.0, _chunk(choices=False, usage=NS(prompt_tokens=40, completion_tokens=9)))],
        [(0.9, _chunk(content="all ")), (0.1, _chunk(content="done", finish="stop")),
         (0.0, _chunk(choices=False, usage=NS(prompt_tokens=60, completion_tokens=4)))],
    ])
    model = OpenAICompatModel(inst, client, "local-test", provider_name="ollama")

    @inst.tool("lookup")
    def lookup(q: str):
        return "r"

    assert run_agent(inst, model, {"lookup": lookup}, Task("r2", "demo", "find x"), tool_defs=TOOLS) == "success"
    chats = sorted(traced.by_op("chat"), key=lambda s: s.start_time)
    assert chats[0].attributes[C.RESPONSE_TTFC] == pytest.approx(1.5)
    assert chats[1].attributes[C.RESPONSE_TTFC] == pytest.approx(0.9)
    assert chats[0].attributes[C.USAGE_INPUT_TOKENS] == 40 and chats[1].attributes[C.USAGE_OUTPUT_TOKENS] == 4
    assert chats[0].attributes[C.PROVIDER_NAME] == "ollama"
    assert chats[0].attributes[C.SERVER_ADDRESS] == "localhost" and chats[0].attributes[C.SERVER_PORT] == 11434
    assert calls[0]["stream_options"] == {"include_usage": True}
    tool = traced.by_op("execute_tool")[0]
    assert tool.attributes[C.TOOL_CALL_ID] == "call_1"


def test_openai_message_conversion_serialises_arguments():
    msgs = to_openai_messages([{"role": "assistant", "content": "", "tool_calls": [{"id": "a", "name": "t", "arguments": {"x": 1}}]}])
    assert msgs[0]["tool_calls"][0]["function"] == {"name": "t", "arguments": '{"x": 1}'}
    assert msgs[0]["content"] is None


def test_adapter_error_marks_the_span_without_the_message(traced):
    inst, clock = traced.inst, traced.clock

    class Boom:
        def stream(self, **kwargs):
            raise RuntimeError("CANARY credential-should-not-appear")

    model = AnthropicModel(inst, NS(messages=Boom(), base_url="https://api.example.test/"), "claude-test")
    with pytest.raises(RuntimeError), inst.run(task_type="demo"):
        model.complete([{"role": "user", "content": "x"}], [], step=0)
    chat = traced.by_op("chat")[0]
    assert chat.attributes[C.ERROR_TYPE] == "RuntimeError"
    assert "CANARY" not in repr(chat.status.description) and "CANARY" not in repr(dict(chat.attributes))
    del clock
