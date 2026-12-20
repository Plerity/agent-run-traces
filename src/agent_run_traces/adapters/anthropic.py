"""Model client for the Anthropic SDK, instrumented.

`AnthropicModel.complete` opens a `chat {model}` span, streams the response,
marks the first chunk (any text, thinking or tool-call piece) and closes the span
with the provider's token counts and stop reason. It takes the agent loop's
neutral messages (OpenAI-style roles; tool calls as `{id, name, arguments}`) and
tool definitions (`{name, description, parameters}`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

from .. import conventions as C
from ..agent import ModelResponse, ToolRequest
from ..instrument import Instrumentor


def to_anthropic_messages(messages: Sequence[Mapping[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    system = ""
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "system":
            system = m["content"]
        elif role == "user":
            out.append({"role": "user", "content": m["content"]})
        elif role == "assistant":
            blocks: list[dict[str, Any]] = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for c in m.get("tool_calls", []):
                blocks.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]})
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
    return system, out


class AnthropicModel:
    def __init__(
        self, inst: Instrumentor, client: Any, model: str, *, max_tokens: int = 1024, temperature: float | None = None,
        prompt_name: str | None = None, prompt_version: str | None = None,
    ) -> None:
        self.inst, self.client, self.model = inst, client, model
        self.max_tokens, self.temperature = max_tokens, temperature
        self.prompt_name, self.prompt_version = prompt_name, prompt_version
        parsed = urlparse(str(getattr(client, "base_url", "")))
        self._host, self._port = parsed.hostname, parsed.port

    def complete(self, messages: list[dict[str, Any]], tools: Sequence[Mapping[str, Any]], *, step: int) -> ModelResponse:
        system, msgs = to_anthropic_messages(messages)
        kwargs: dict[str, Any] = {"model": self.model, "max_tokens": self.max_tokens, "messages": msgs}
        if system:
            kwargs["system"] = system
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if tools:
            kwargs["tools"] = [
                {"name": t["name"], "description": t.get("description", ""), "input_schema": t["parameters"]} for t in tools
            ]
        with self.inst.model_call(
            model=self.model, provider="anthropic", stream=True, messages=messages, step=step,
            prompt_name=self.prompt_name, prompt_version=self.prompt_version, max_tokens=self.max_tokens,
            temperature=self.temperature, server_address=self._host, server_port=self._port,
        ) as call:
            with self.client.messages.stream(**kwargs) as stream:
                for event in stream:
                    etype = getattr(event, "type", "")
                    if etype == "content_block_start":
                        block = event.content_block
                        if getattr(block, "type", "") == "tool_use":
                            call.first_chunk()
                            call.milestone("tool_call_started", **{C.TOOL_NAME: block.name})
                    elif etype == "content_block_delta":
                        d = event.delta
                        payload = getattr(d, "text", None) or getattr(d, "partial_json", None) or getattr(d, "thinking", None)
                        if payload:
                            call.chunk()
                final = stream.get_final_message()
            u = final.usage
            input_tokens = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) + (
                getattr(u, "cache_creation_input_tokens", 0) or 0
            )
            text = "".join(b.text for b in final.content if getattr(b, "type", "") == "text") or None
            calls = [
                ToolRequest(b.id, b.name, dict(b.input)) for b in final.content if getattr(b, "type", "") == "tool_use"
            ]
            call.finish(
                input_tokens=input_tokens, output_tokens=u.output_tokens, finish_reason=final.stop_reason,
                response_id=final.id, response_model=final.model,
                output=[{"text": text, "tool_calls": [c.name for c in calls]}],
            )
        return ModelResponse(text=text, tool_calls=calls, finish_reason=final.stop_reason)
