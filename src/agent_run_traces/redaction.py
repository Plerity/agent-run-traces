"""Redaction: what may reach a span.

By default no prompt, completion, tool argument or tool result is recorded. A
span carries a digest and a size in bytes instead. `capture_content=True` (or the
environment variable `AGENT_RUN_TRACES_CAPTURE_CONTENT=1`) switches the opt-in
content attributes on.

A digest is a truncated SHA-256 of the canonical JSON of the value. A plain hash
of a short or guessable value (a customer id, a yes/no flag) can be reversed by
trying candidates. Set `AGENT_RUN_TRACES_DIGEST_KEY` (any secret string) and the
digest becomes an HMAC-SHA-256 under that key, which cannot be tested offline
without it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any

CAPTURE_ENV = "AGENT_RUN_TRACES_CAPTURE_CONTENT"
KEY_ENV = "AGENT_RUN_TRACES_DIGEST_KEY"
DIGEST_HEX_CHARS = 16


def canonical_bytes(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("utf-8")
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=repr, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return repr(value).encode("utf-8")


class Redactor:
    def __init__(self, capture_content: bool | None = None, digest_key: str | bytes | None = None) -> None:
        if capture_content is None:
            capture_content = os.environ.get(CAPTURE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}
        self.capture_content = capture_content
        key = digest_key if digest_key is not None else os.environ.get(KEY_ENV)
        self._key = key.encode("utf-8") if isinstance(key, str) else key

    @property
    def keyed(self) -> bool:
        return bool(self._key)

    def digest(self, value: Any) -> str:
        raw = canonical_bytes(value)
        if self._key:
            full = hmac.new(self._key, raw, hashlib.sha256).hexdigest()
        else:
            full = hashlib.sha256(raw).hexdigest()
        return full[:DIGEST_HEX_CHARS]

    @staticmethod
    def size(value: Any) -> int:
        return len(canonical_bytes(value))

    def content(self, value: Any) -> str | None:
        """The value as a JSON string if content capture is on, else None."""
        if not self.capture_content:
            return None
        if isinstance(value, str):
            return value
        return json.dumps(value, sort_keys=True, default=repr, ensure_ascii=False)
