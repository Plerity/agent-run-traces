from __future__ import annotations

import pytest

from agent_run_traces import conventions as C
from agent_run_traces.clock import VirtualClock
from agent_run_traces.instrument import Instrumentor, RetryPolicy, ToolError


def test_run_is_one_trace_with_children_under_one_root(traced):
    inst, clock = traced.inst, traced.clock

    @inst.tool("lookup", size_of=lambda a: a["n_bytes"])
    def lookup(n_bytes: int):
        clock.sleep(0.5)
        return "ok"

    with inst.run(task_type="demo", run_id="r1") as run:
        with inst.model_call(model="m1", provider="synthetic", messages=[{"role": "user", "content": "x"}]) as call:
            clock.sleep(0.2)
            call.first_chunk()
            clock.sleep(0.3)
            call.finish(input_tokens=10, output_tokens=4, finish_reason="stop", response_id="resp", response_model="m1", output="y")
        inst.record_guard("repeat-call-limit", True, target="lookup")
        lookup(n_bytes=2048)
        run.set_outcome("success")

    spans = traced.spans
    assert {s.context.trace_id for s in spans} == {spans[0].context.trace_id}
    root = next(s for s in spans if s.parent is None)
    assert root.name == "invoke_agent test-agent"
    assert root.attributes[C.OPERATION_NAME] == "invoke_agent"
    assert root.attributes[C.USAGE_INPUT_TOKENS] == 10 and root.attributes[C.RUN_TOOL_CALLS] == 1
    assert root.attributes[C.RUN_OUTCOME] == "success"
    children = [s for s in spans if s is not root]
    assert len(children) == 3  # chat, guard, tool
    assert all(s.parent.span_id == root.context.span_id for s in children)

    chat = traced.by_op("chat")[0]
    assert chat.name == "chat m1"
    assert chat.attributes[C.PROVIDER_NAME] == "synthetic"
    assert chat.attributes[C.RESPONSE_TTFC] == pytest.approx(0.2)
    assert list(chat.attributes[C.RESPONSE_FINISH_REASONS]) == ["stop"]
    assert [e.name for e in chat.events] == [C.EVENT_FIRST_CHUNK, C.EVENT_LAST_CHUNK]
    tool = traced.by_op("execute_tool")[0]
    assert tool.name == "execute_tool lookup"
    assert tool.attributes[C.INPUT_SIZE] == 2048
    assert (tool.end_time - tool.start_time) / 1e9 == pytest.approx(0.5)


def test_retry_makes_one_span_per_attempt_and_a_backoff_between(traced):
    inst, clock = traced.inst, traced.clock
    calls = {"n": 0}

    @inst.tool("flaky", retry=RetryPolicy(max_attempts=3, backoff_s=0.25))
    def flaky():
        calls["n"] += 1
        clock.sleep(0.1)
        if calls["n"] < 3:
            raise ToolError("upstream_unavailable", retriable=True)
        return "fine"

    with inst.run(task_type="demo") as run:
        assert flaky(_call_id="call_x") == "fine"
        run.set_outcome("success")
    tools = sorted(traced.by_op("execute_tool"), key=lambda s: s.start_time)
    assert [t.attributes[C.RETRY_ATTEMPT] for t in tools] == [1, 2, 3]
    assert [t.attributes.get(C.ERROR_TYPE) for t in tools] == ["upstream_unavailable", "upstream_unavailable", None]
    assert {t.attributes[C.TOOL_CALL_ID] for t in tools} == {"call_x"}
    backoffs = [s for s in traced.spans if s.name == C.SPAN_BACKOFF]
    assert [b.attributes[C.BACKOFF_SECONDS] for b in backoffs] == [0.25, 0.5]
    root = next(s for s in traced.spans if s.parent is None)
    assert root.attributes[C.RUN_RETRIES] == 2


def test_failure_after_all_attempts_raises_and_marks_the_span(traced):
    inst = traced.inst

    @inst.tool("always", retry=RetryPolicy(max_attempts=2))
    def always():
        raise ToolError("upstream_unavailable", retriable=True)

    with pytest.raises(ToolError), inst.run(task_type="demo"):
        always()
    root = next(s for s in traced.spans if s.parent is None)
    assert root.attributes[C.RUN_OUTCOME] == "exception"
    assert root.status.status_code.name == "ERROR"


def test_non_retriable_error_is_not_retried(traced):
    inst = traced.inst
    n = {"c": 0}

    @inst.tool("bad", retry=RetryPolicy(max_attempts=3))
    def bad():
        n["c"] += 1
        raise ValueError("nope")

    with pytest.raises(ValueError), inst.run(task_type="demo"):
        bad()
    assert n["c"] == 1
    assert traced.by_op("execute_tool")[0].attributes[C.ERROR_TYPE] == "ValueError"


def test_guard_decisions_carry_rule_id_and_decision(traced):
    inst = traced.inst
    with inst.run(task_type="demo"):
        inst.record_guard("tool-allowlist", True, target="a")
        inst.record_guard("repeat-call-limit", False, reason="repeat_limit", target="a")
    guards = [s for s in traced.spans if s.name.startswith(C.SPAN_GUARD_PREFIX)]
    by_rule = {g.attributes[C.GUARD_RULE_ID]: g for g in guards}
    assert by_rule["tool-allowlist"].attributes[C.GUARD_DECISION] == "allowed"
    assert by_rule["repeat-call-limit"].attributes[C.GUARD_DECISION] == "blocked"
    assert by_rule["repeat-call-limit"].attributes[C.GUARD_REASON] == "repeat_limit"
    root = next(s for s in traced.spans if s.parent is None)
    assert root.attributes[C.RUN_GUARD_BLOCKS] == 1


def test_disabled_instrumentor_creates_no_spans_but_still_runs_and_retries():
    clock = VirtualClock(0)
    inst = Instrumentor.disabled(clock=clock)
    calls = {"n": 0}

    @inst.tool("flaky", retry=RetryPolicy(max_attempts=3, backoff_s=1.0))
    def flaky():
        calls["n"] += 1
        if calls["n"] < 2:
            raise ToolError("upstream_unavailable", retriable=True)
        return 7

    with inst.run(task_type="demo") as run:
        with inst.model_call(model="m", provider="p") as call:
            call.first_chunk()
            call.finish(input_tokens=1)
        assert flaky() == 7
        run.set_outcome("success")
    assert calls["n"] == 2
    assert clock.now_ns() == 1_000_000_000  # the backoff still elapsed on the clock


def test_conventional_names_match_the_pinned_release():
    assert C.SEMCONV_VERSION == "v0.1.0"
    assert C.PROVIDER_NAME == "gen_ai.provider.name"  # earlier drafts used gen_ai.system
    assert C.RESPONSE_TTFC == "gen_ai.response.time_to_first_chunk"
    own = {n for n in vars(C).values() if isinstance(n, str) and n.startswith("agent_run.")}
    assert own and not (own & C.CONVENTIONAL_ATTRIBUTES)
