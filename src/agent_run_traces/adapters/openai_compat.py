"""Model client for any OpenAI-compatible chat endpoint (a local Ollama server, vLLM, a hosted API), instrumented.

Streams `chat.completions`, marks the first chunk (content, reasoning or a
tool-call piece), and reads the token counts from the final usage chunk that
`stream_options={"include_usage": True}` asks for. A server that sends no usage
chunk leaves the token attributes unset and the schema check reports that.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

from .. import conventions as C
from ..agent import ModelResponse, ToolRequest
from ..instrument import Instrumentor


def to_openai_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant", "content": m.get("content") or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}}
                    for c in m["tool_calls"]
                ],
            })
        else:
            out.append(dict(m))
    return out


class OpenAICompatModel:
    def __init__(
        self, inst: Instrumentor, client: Any, model: str, *, provider_name: str = "openai", max_tokens: int = 1024,
        temperature: float | None = None, prompt_name: str | None = None, prompt_version: str | None = None,
    ) -> None:
        self.inst, self.client, self.model, self.provider_name = inst, client, model, provider_name
        self.max_tokens, self.temperature = max_tokens, temperature
        self.prompt_name, self.prompt_version = prompt_name, prompt_version
        parsed = urlparse(str(getattr(client, "base_url", "")))
        self._host, self._port = parsed.hostname, parsed.port

    def complete(self, messages: list[dict[str, Any]], tools: Sequence[Mapping[str, Any]], *, step: int) -> ModelResponse:
        kwargs: dict[str, Any] = {
            "model": self.model, "messages": to_openai_messages(messages), "stream": True,
            "stream_options": {"include_usage": True}, "max_tokens": self.max_tokens,
        }
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if tools:
            kwargs["tools"] = [
                {"type": "function", "function": {"name": t["name"], "description": t.get("description", ""), "parameters": t["parameters"]}}
                for t in tools
            ]
        text_parts: list[str] = []
        pending: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        usage = None
        response_id: str | None = None
        response_model: str | None = None
        with self.inst.model_call(
            model=self.model, provider=self.provider_name, stream=True, messages=messages, step=step,
            prompt_name=self.prompt_name, prompt_version=self.prompt_version, max_tokens=self.max_tokens,
            temperature=self.temperature, server_address=self._host, server_port=self._port,
        ) as call:
            for chunk in self.client.chat.completions.create(**kwargs):
                response_id = response_id or getattr(chunk, "id", None)
                response_model = response_model or getattr(chunk, "model", None)
                if getattr(chunk, "usage", None):
                    usage = chunk.usage
                for choice in chunk.choices or []:
                    d = choice.delta
                    extra = getattr(d, "model_extra", None) or {}
                    reasoning = extra.get("reasoning") or extra.get("reasoning_content")
                    if d.content or reasoning:
                        call.chunk()
                        if d.content:
                            text_parts.append(d.content)
                    for tc in d.tool_calls or []:
                        slot = pending.setdefault(tc.index, {"id": None, "name": "", "args": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            if not slot["name"]:
                                call.chunk()
                                call.milestone("tool_call_started", **{C.TOOL_NAME: tc.function.name})
                            slot["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["args"] += tc.function.arguments
                    if choice.finish_reason:
                        finish_reason = choice.finish_reason
            calls: list[ToolRequest] = []
            for i, slot in sorted(pending.items()):
                try:
                    args = json.loads(slot["args"]) if slot["args"] else {}
                except json.JSONDecodeError:
                    args = {}
                calls.append(ToolRequest(
                    slot["id"] or f"call_{step}_{i}", slot["name"], args if isinstance(args, dict) else {},
                    supplied_by_model=bool(slot["id"]),  # a made-up id pairs messages only; it is never exported as the conventional id
                ))
            text = "".join(text_parts) or None
            call.finish(
                input_tokens=getattr(usage, "prompt_tokens", None), output_tokens=getattr(usage, "completion_tokens", None),
                finish_reason=finish_reason, response_id=response_id, response_model=response_model,
                output=[{"text": text, "tool_calls": [c.name for c in calls]}],
            )
        return ModelResponse(text=text, tool_calls=calls, finish_reason=finish_reason)
