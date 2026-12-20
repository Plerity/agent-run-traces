"""A small tool-using agent loop, instrumented through `Instrumentor`.

The loop is deliberately plain: ask the model, run the tool calls it names (after
the guard has looked at each one), feed the results back, stop on a final answer.
The workload replay and the live runs both drive this one loop; only the model
client and the tools differ. Any other loop can be traced the same way: wrap the
run in `inst.run(...)`, the model calls in `inst.model_call(...)` (or use an
adapter) and the tools with `inst.tool(...)`.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from .instrument import Instrumentor, ToolError


@dataclass
class ToolRequest:
    id: str
    name: str
    arguments: dict[str, Any]
    supplied_by_model: bool = True  # False when the server sent no id and the adapter made one up to pair messages


@dataclass
class ModelResponse:
    text: str | None
    tool_calls: list[ToolRequest] = field(default_factory=list)
    finish_reason: str | None = None


class ModelClient(Protocol):
    def complete(self, messages: list[dict[str, Any]], tools: Sequence[Mapping[str, Any]], *, step: int) -> ModelResponse: ...


@dataclass
class Task:
    run_id: str
    task_type: str
    prompt: str
    system: str = "You are a careful assistant. Use the tools when you need them."


class GuardPolicy:
    """Two rules checked before every tool call: an allowlist and a repeat limit.

    Each rule writes its own guard span. A call is blocked by the first rule that
    says no.
    """

    ALLOWLIST = "tool-allowlist"
    REPEAT = "repeat-call-limit"

    def __init__(self, allowed_tools: Sequence[str], repeat_limit: int = 4) -> None:
        self.allowed = set(allowed_tools)
        self.repeat_limit = repeat_limit
        self._seen: Counter[tuple[str, str]] = Counter()

    def check(self, inst: Instrumentor, name: str, arguments: Mapping[str, Any]) -> tuple[bool, str | None]:
        with inst.guard(self.ALLOWLIST, target=name) as g:
            if name not in self.allowed:
                g.block("unknown_tool")
                return False, self.ALLOWLIST
        key = (name, json.dumps(arguments, sort_keys=True, default=repr))
        with inst.guard(self.REPEAT, target=name) as g:
            if self._seen[key] >= self.repeat_limit:
                g.block("repeat_limit")
                return False, self.REPEAT
            self._seen[key] += 1
        return True, None


def run_agent(
    inst: Instrumentor,
    model: ModelClient,
    tools: Mapping[str, Callable[..., Any]],
    task: Task,
    *,
    policy: GuardPolicy | None = None,
    tool_defs: Sequence[Mapping[str, Any]] = (),
    max_steps: int = 12,
    agent_name: str | None = None,
) -> str:
    """Run one task. Returns the run outcome: success, guard_blocked, tool_failed or step_budget_exhausted."""
    policy = policy or GuardPolicy(list(tools))
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": task.system},
        {"role": "user", "content": task.prompt},
    ]
    with inst.run(task_type=task.task_type, run_id=task.run_id, agent_name=agent_name) as run:
        pending: str | None = None
        for step in range(max_steps + 1):
            if step >= max_steps:
                inst.record_guard("step-budget", False, reason="max_steps")
                pending = "step_budget_exhausted"
                break
            resp = model.complete(messages, tool_defs, step=step)
            if not resp.tool_calls:
                break
            messages.append({
                "role": "assistant", "content": resp.text or "",
                "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in resp.tool_calls],
            })
            for call in resp.tool_calls:
                allowed, _rule = policy.check(inst, call.name, call.arguments)
                if not allowed:
                    pending = pending or "guard_blocked"
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": "blocked by policy"})
                    continue
                try:
                    result = tools[call.name](**call.arguments, _call_id=call.id if call.supplied_by_model else None)
                    content = result if isinstance(result, str) else json.dumps(result, default=repr)
                except ToolError:
                    pending = pending or "tool_failed"
                    content = "tool failed"
                except Exception:
                    pending = pending or "tool_failed"
                    content = "tool failed"
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        run.set_outcome(pending or "success")
    return pending or "success"
