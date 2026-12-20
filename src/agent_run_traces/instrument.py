"""The instrumentation: turn an agent loop into one trace per run.

Span tree for one run (names follow the GenAI conventions where one exists):

    invoke_agent {agent}                        root, one per run
      chat {model}                              one per model call (CLIENT)
      agent_run.guard {rule}                    one per guard decision
      execute_tool {tool}                       one per tool attempt
      agent_run.backoff                         the wait between two attempts

Nothing here records a prompt, a completion, a tool argument or a tool result
unless the `Redactor` is told to capture content; see `redaction.py`.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import inspect
import itertools
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from . import conventions as C
from .clock import Clock, SystemClock
from .redaction import Redactor

__version__ = "0.1.0"
F = TypeVar("F", bound=Callable[..., Any])


class ToolError(Exception):
    """A tool failure with a low-cardinality `error_type` (the only part exported).

    The message is for the caller; it is never written to a span.
    """

    def __init__(self, error_type: str, message: str = "", *, retriable: bool = False) -> None:
        super().__init__(message or error_type)
        self.error_type = error_type
        self.retriable = retriable


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    backoff_s: float = 0.25
    factor: float = 2.0

    def delay(self, attempt: int) -> float:
        return self.backoff_s * (self.factor ** (attempt - 1))

    def should_retry(self, exc: BaseException) -> bool:
        return isinstance(exc, ToolError) and exc.retriable


def error_type_of(exc: BaseException) -> str:
    return exc.error_type if isinstance(exc, ToolError) else type(exc).__qualname__


@dataclass
class _RunState:
    input_tokens: int = 0
    output_tokens: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    retries: int = 0
    guard_blocks: int = 0
    outcome: str | None = None


_current_run: contextvars.ContextVar[_RunState | None] = contextvars.ContextVar("agent_run_traces_run", default=None)


class _Null:
    """The handle returned when instrumentation is off: every method does nothing."""

    def __getattr__(self, _name: str) -> Callable[..., None]:
        return lambda *a, **k: None


_NULL = _Null()


class Instrumentor:
    def __init__(
        self,
        tracer: trace.Tracer | None = None,
        *,
        redactor: Redactor | None = None,
        clock: Clock | None = None,
        agent_name: str = "agent",
        enabled: bool = True,
    ) -> None:
        self._tracer = tracer or trace.get_tracer("agent_run_traces", __version__)
        self.redactor = redactor or Redactor()
        self.clock: Clock = clock or SystemClock()
        self.agent_name = agent_name
        self.enabled = enabled
        self._call_seq = itertools.count(1)
        self._run_seq = itertools.count(1)

    @classmethod
    def disabled(cls, clock: Clock | None = None) -> Instrumentor:
        return cls(clock=clock, enabled=False)

    # -- plumbing ---------------------------------------------------------------
    @contextlib.contextmanager
    def _span(self, name: str, kind: SpanKind, attributes: Mapping[str, Any]) -> Iterator[trace.Span]:
        span = self._tracer.start_span(
            name, kind=kind, attributes={k: v for k, v in attributes.items() if v is not None},
            start_time=self.clock.now_ns(),
        )
        with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
            try:
                yield span
            except BaseException as exc:
                kind_name = error_type_of(exc)
                span.set_attribute(C.ERROR_TYPE, kind_name)
                span.set_status(Status(StatusCode.ERROR, kind_name))  # type only: never the message
                raise
            finally:
                span.end(end_time=self.clock.now_ns())

    # -- run --------------------------------------------------------------------
    @contextlib.contextmanager
    def run(
        self, *, task_type: str, run_id: str | None = None, agent_name: str | None = None,
        agent_version: str | None = None, attributes: Mapping[str, Any] | None = None,
    ) -> Iterator[Any]:
        if not self.enabled:
            state = _RunState()
            token = _current_run.set(state)
            try:
                yield RunHandle(None, state, self)
            finally:
                _current_run.reset(token)
            return
        name = agent_name or self.agent_name
        attrs: dict[str, Any] = {
            C.OPERATION_NAME: C.OP_INVOKE_AGENT, C.AGENT_NAME: name, C.AGENT_VERSION: agent_version,
            C.TASK_TYPE: task_type, C.RUN_ID: run_id or f"run-{next(self._run_seq):06d}", **(attributes or {}),
        }
        state = _RunState()
        token = _current_run.set(state)
        try:
            with self._span(f"{C.OP_INVOKE_AGENT} {name}", SpanKind.INTERNAL, attrs) as span:
                handle = RunHandle(span, state, self)
                try:
                    yield handle
                except BaseException:
                    state.outcome = state.outcome or "exception"
                    raise
                finally:
                    handle._finish()
        finally:
            _current_run.reset(token)

    # -- model call -------------------------------------------------------------
    @contextlib.contextmanager
    def model_call(
        self, *, model: str, provider: str, stream: bool = True, messages: Any = None, step: int | None = None,
        prompt_name: str | None = None, prompt_version: str | None = None, max_tokens: int | None = None,
        temperature: float | None = None, server_address: str | None = None, server_port: int | None = None,
    ) -> Iterator[Any]:
        if not self.enabled:
            yield _NULL
            return
        attrs: dict[str, Any] = {
            C.OPERATION_NAME: C.OP_CHAT, C.PROVIDER_NAME: provider, C.REQUEST_MODEL: model, C.REQUEST_STREAM: stream,
            C.PROMPT_NAME: prompt_name, C.PROMPT_VERSION: prompt_version, C.REQUEST_MAX_TOKENS: max_tokens,
            C.REQUEST_TEMPERATURE: temperature, C.SERVER_ADDRESS: server_address, C.SERVER_PORT: server_port,
            C.STEP: step,
        }
        if messages is not None:
            attrs[C.PROMPT_DIGEST] = self.redactor.digest(messages)
            attrs[C.PROMPT_SIZE] = self.redactor.size(messages)
            attrs[C.INPUT_MESSAGES] = self.redactor.content(messages)
        with self._span(f"{C.OP_CHAT} {model}", SpanKind.CLIENT, attrs) as span:
            handle = ModelCall(span, self, stream)
            try:
                yield handle
            finally:
                handle._close()

    # -- tools ------------------------------------------------------------------
    def new_call_id(self) -> str:
        return f"call_{next(self._call_seq):06d}"

    @contextlib.contextmanager
    def tool_call(
        self, name: str, arguments: Any, *, call_id: str | None = None, input_size: int | None = None,
        attempt: int = 1, max_attempts: int | None = None, tool_type: str = "function",
        local_call_id: str | None = None,
    ) -> Iterator[Any]:
        """`call_id` is the id the model or provider supplied; it goes under `gen_ai.tool.call.id`.
        With none, an id made here goes under `agent_run.tool.call_id` instead, so a locally made
        value is never exported under the conventional name."""
        if not self.enabled:
            yield _NULL
            return
        attrs: dict[str, Any] = {
            C.OPERATION_NAME: C.OP_EXECUTE_TOOL, C.TOOL_NAME: name, C.TOOL_TYPE: tool_type,
            C.TOOL_CALL_ID: call_id,
            C.TOOL_LOCAL_CALL_ID: None if call_id else (local_call_id or self.new_call_id()),
            C.AGENT_NAME: self.agent_name,
            C.ARGS_DIGEST: self.redactor.digest(arguments), C.ARGS_SIZE: self.redactor.size(arguments),
            C.INPUT_SIZE: input_size, C.RETRY_ATTEMPT: attempt, C.RETRY_MAX_ATTEMPTS: max_attempts,
            C.TOOL_CALL_ARGUMENTS: self.redactor.content(arguments),
        }
        state = _current_run.get()
        if state is not None:
            state.tool_calls += 1
        with self._span(f"{C.OP_EXECUTE_TOOL} {name}", SpanKind.INTERNAL, attrs) as span:
            yield ToolCall(span, self)

    def backoff(self, seconds: float, *, next_attempt: int) -> None:
        state = _current_run.get()
        if state is not None:
            state.retries += 1
        if not self.enabled:
            self.clock.sleep(seconds)
            return
        with self._span(C.SPAN_BACKOFF, SpanKind.INTERNAL, {C.BACKOFF_SECONDS: seconds, C.RETRY_ATTEMPT: next_attempt}):
            self.clock.sleep(seconds)

    def tool(
        self, name: str | None = None, *, size_of: Callable[[Mapping[str, Any]], int | None] | None = None,
        retry: RetryPolicy | None = None, tool_type: str = "function",
    ) -> Callable[[F], F]:
        """Decorator: one `execute_tool` span per attempt, retries with a backoff span between."""

        def decorate(fn: F) -> F:
            tool_name = name or fn.__name__
            sig = inspect.signature(fn)

            @functools.wraps(fn)
            def wrapper(*args: Any, _call_id: str | None = None, **kwargs: Any) -> Any:
                try:
                    bound = sig.bind(*args, **kwargs)
                    arguments: dict[str, Any] = dict(bound.arguments)
                except TypeError:
                    arguments = {"args": list(args), **kwargs}
                size = None
                if size_of is not None:
                    with contextlib.suppress(Exception):
                        size = size_of(arguments)
                local_id = None if _call_id else self.new_call_id()  # shared by every attempt of this call
                attempt = 1
                while True:
                    try:
                        with self.tool_call(
                            tool_name, arguments, call_id=_call_id, local_call_id=local_id, input_size=size, attempt=attempt,
                            max_attempts=retry.max_attempts if retry else None, tool_type=tool_type,
                        ) as tc:
                            result = fn(*args, **kwargs)
                            tc.set_result(result)
                        return result
                    except Exception as exc:
                        if retry is not None and attempt < retry.max_attempts and retry.should_retry(exc):
                            self.backoff(retry.delay(attempt), next_attempt=attempt + 1)
                            attempt += 1
                            continue
                        raise

            return wrapper  # type: ignore[return-value]

        return decorate

    # -- guards -----------------------------------------------------------------
    @contextlib.contextmanager
    def guard(self, rule_id: str, *, target: str | None = None) -> Iterator[Any]:
        if not self.enabled:
            handle = GuardHandle(None, self)
            yield handle
            self._count_block(handle)
            return
        with self._span(
            f"{C.SPAN_GUARD_PREFIX}{rule_id}", SpanKind.INTERNAL, {C.GUARD_RULE_ID: rule_id, C.GUARD_TARGET: target},
        ) as span:
            handle = GuardHandle(span, self)
            try:
                yield handle
            finally:
                span.set_attribute(C.GUARD_DECISION, "blocked" if handle.blocked else "allowed")
                if handle.reason:
                    span.set_attribute(C.GUARD_REASON, handle.reason)
                self._count_block(handle)

    def record_guard(self, rule_id: str, allowed: bool, *, reason: str | None = None, target: str | None = None) -> None:
        with self.guard(rule_id, target=target) as g:
            if not allowed:
                g.block(reason)

    def _count_block(self, handle: GuardHandle) -> None:
        state = _current_run.get()
        if state is not None and handle.blocked:
            state.guard_blocks += 1


class RunHandle:
    def __init__(self, span: trace.Span | None, state: _RunState, inst: Instrumentor) -> None:
        self._span, self._state, self._inst = span, state, inst

    def set_outcome(self, outcome: str) -> None:
        self._state.outcome = outcome

    def set_attribute(self, key: str, value: Any) -> None:
        if self._span is not None and value is not None:
            self._span.set_attribute(key, value)

    def _finish(self) -> None:
        if self._span is None:
            return
        s, st = self._span, self._state
        outcome = st.outcome or "success"
        s.set_attribute(C.RUN_OUTCOME, outcome)
        s.set_attribute(C.USAGE_INPUT_TOKENS, st.input_tokens)
        s.set_attribute(C.USAGE_OUTPUT_TOKENS, st.output_tokens)
        s.set_attribute(C.RUN_MODEL_CALLS, st.model_calls)
        s.set_attribute(C.RUN_TOOL_CALLS, st.tool_calls)
        s.set_attribute(C.RUN_RETRIES, st.retries)
        s.set_attribute(C.RUN_GUARD_BLOCKS, st.guard_blocks)
        if outcome != "success":
            s.set_attribute(C.ERROR_TYPE, outcome)
            s.set_status(Status(StatusCode.ERROR, outcome))


class ModelCall:
    def __init__(self, span: trace.Span, inst: Instrumentor, stream: bool) -> None:
        self._span, self._inst, self._stream = span, inst, stream
        self._start_ns = inst.clock.now_ns()
        self._first_ns: int | None = None
        self._chunks = 0
        self._finished = False

    def first_chunk(self) -> None:
        """Call when the first non-empty piece of output arrives (text, reasoning or a tool-call delta)."""
        self._chunks += 1
        if self._first_ns is None:
            self._first_ns = self._inst.clock.now_ns()
            self._span.add_event(C.EVENT_FIRST_CHUNK, timestamp=self._first_ns)

    def chunk(self) -> None:
        if self._first_ns is None:
            self.first_chunk()
        else:
            self._chunks += 1

    def milestone(self, name: str, **attributes: Any) -> None:
        self._span.add_event(f"agent_run.stream.{name}", attributes=attributes or None, timestamp=self._inst.clock.now_ns())

    def finish(
        self, *, input_tokens: int | None = None, output_tokens: int | None = None, finish_reason: str | None = None,
        response_id: str | None = None, response_model: str | None = None, output: Any = None,
    ) -> None:
        s = self._span
        if self._chunks:
            self.milestone("last_chunk")
        for key, val in (
            (C.USAGE_INPUT_TOKENS, input_tokens), (C.USAGE_OUTPUT_TOKENS, output_tokens),
            (C.RESPONSE_ID, response_id), (C.RESPONSE_MODEL, response_model),
        ):
            if val is not None:
                s.set_attribute(key, val)
        if finish_reason is not None:
            s.set_attribute(C.RESPONSE_FINISH_REASONS, [finish_reason])
        if output is not None:
            s.set_attribute(C.COMPLETION_DIGEST, self._inst.redactor.digest(output))
            s.set_attribute(C.COMPLETION_SIZE, self._inst.redactor.size(output))
            content = self._inst.redactor.content(output)
            if content is not None:
                s.set_attribute(C.OUTPUT_MESSAGES, content)
        state = _current_run.get()
        if state is not None:
            state.input_tokens += input_tokens or 0
            state.output_tokens += output_tokens or 0
        self._finished = True

    def _close(self) -> None:
        s = self._span
        if self._first_ns is not None:
            s.set_attribute(C.RESPONSE_TTFC, (self._first_ns - self._start_ns) / 1e9)
        if self._chunks:
            s.set_attribute(C.STREAM_CHUNKS, self._chunks)
        state = _current_run.get()
        if state is not None:
            state.model_calls += 1


class ToolCall:
    def __init__(self, span: trace.Span, inst: Instrumentor) -> None:
        self._span, self._inst = span, inst

    def set_result(self, result: Any) -> None:
        r = self._inst.redactor
        self._span.set_attribute(C.RESULT_SIZE, r.size(result))
        self._span.set_attribute(C.RESULT_DIGEST, r.digest(result))
        content = r.content(result)
        if content is not None:
            self._span.set_attribute(C.TOOL_CALL_RESULT, content)


class GuardHandle:
    def __init__(self, span: trace.Span | None, inst: Instrumentor) -> None:
        self._span, self._inst = span, inst
        self.blocked = False
        self.reason: str | None = None

    def allow(self) -> None:
        self.blocked = False

    def block(self, reason: str | None = None) -> None:
        """`reason` must be a short code, not free text: it is exported."""
        self.blocked = True
        self.reason = reason
