"""Replay a recorded workload without any model.

A `ScriptedModel` plays back recorded token counts and timings and a
`ScriptedToolbox` plays back recorded tool latencies and errors, both on a
simulated clock, so 200 runs take seconds. The agent loop, the guard and every
instrumentation call are the real ones.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .. import conventions as C
from ..agent import GuardPolicy, ModelResponse, Task, ToolRequest, run_agent
from ..clock import VirtualClock
from ..instrument import Instrumentor, RetryPolicy, ToolError
from . import spec as S
from .generate import BASE_START_NS

SYNTHETIC_PROVIDER = "synthetic"
AGENT_NAME = "synthetic-agent"


class ScriptedModel:
    def __init__(self, inst: Instrumentor, clock: VirtualClock, script: Mapping[str, Any]) -> None:
        self.inst, self.clock, self.script = inst, clock, script

    def complete(self, messages: list[dict[str, Any]], tools: Sequence[Mapping[str, Any]], *, step: int) -> ModelResponse:
        plan = self.script["steps"][step]
        model = self.script["model"]
        call_req = plan["tool_call"]
        with self.inst.model_call(
            model=model, provider=SYNTHETIC_PROVIDER, stream=True, messages=messages, step=step,
            prompt_name=S.PROMPT_NAME, prompt_version=self.script["prompt_version"],
        ) as call:
            self.clock.sleep(plan["ttft_s"])
            call.first_chunk()
            if call_req:
                call.milestone("tool_call_started", **{C.TOOL_NAME: call_req["name"]})
            self.clock.sleep(plan["decode_s"])
            text = None if call_req else f"final answer for {self.script['run_id']}"
            call.finish(
                input_tokens=plan["input_tokens"], output_tokens=plan["output_tokens"],
                finish_reason=plan["finish_reason"], response_id=plan["response_id"], response_model=model,
                output=call_req or text,
            )
        calls = [ToolRequest(call_req["id"], call_req["name"], dict(call_req["arguments"]))] if call_req else []
        return ModelResponse(text=text, tool_calls=calls, finish_reason=plan["finish_reason"])


class ScriptedToolbox:
    """Tool functions that replay recorded attempts in order. A mismatch between the
    script and what the loop asks for raises, rather than silently diverging."""

    def __init__(self, inst: Instrumentor, clock: VirtualClock, script: Mapping[str, Any]) -> None:
        self.clock = clock
        self._queue: deque[dict[str, Any]] = deque(script["tools"].values())
        self._cursor = 0
        policy = RetryPolicy(max_attempts=S.RETRY_MAX_ATTEMPTS, backoff_s=S.RETRY_BACKOFF_S)
        self.tools: dict[str, Callable[..., Any]] = {
            name: inst.tool(name, size_of=lambda a: a.get("n_bytes"), retry=policy)(self._make(name)) for name in S.TOOLS
        }

    def _make(self, name: str) -> Callable[..., Any]:
        def fn(ref: str, n_bytes: int) -> str:
            if not self._queue:
                raise RuntimeError("script has no recorded call left")
            entry = self._queue[0]
            if entry["name"] != name or entry["arguments"] != {"ref": ref, "n_bytes": n_bytes}:
                raise RuntimeError("script and loop diverged")
            attempt = entry["attempts"][self._cursor]
            self._cursor += 1
            self.clock.sleep(attempt["latency_s"])
            if attempt["error"] is not None:
                if self._cursor >= len(entry["attempts"]):
                    self._queue.popleft()
                    self._cursor = 0
                raise ToolError(attempt["error"], retriable=True)
            self._queue.popleft()
            self._cursor = 0
            return "." * entry["result_bytes"]

        fn.__name__ = name
        return fn


def run_script(inst: Instrumentor, clock: VirtualClock, script: Mapping[str, Any]) -> str:
    clock.set_ns(BASE_START_NS + round(script["start_offset_s"] * 1e9))
    toolbox = ScriptedToolbox(inst, clock, script)
    task = Task(run_id=script["run_id"], task_type=script["task_type"], prompt=f"synthetic task {script['run_id']}")
    outcome = run_agent(
        inst, ScriptedModel(inst, clock, script), toolbox.tools, task,
        policy=GuardPolicy(list(S.TOOLS), repeat_limit=S.REPEAT_CALL_LIMIT), agent_name=AGENT_NAME, max_steps=len(script["steps"]) + 2,
    )
    if outcome != script["expected_outcome"]:
        raise RuntimeError(f"{script['run_id']}: loop outcome {outcome} != recorded {script['expected_outcome']}")
    return outcome
