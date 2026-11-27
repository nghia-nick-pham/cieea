"""Offline test doubles. Never call real claude or the network in tests."""

from __future__ import annotations

import json
import subprocess
from typing import Any


def claude_json(
    result: str,
    is_error: bool = False,
    input_tokens: int = 10,
    output_tokens: int = 5,
    duration_ms: int = 123,
) -> str:
    """Build stdout like `claude -p --output-format json` prints."""
    return json.dumps({
        "type": "result",
        "subtype": "error" if is_error else "success",
        "is_error": is_error,
        "result": result,
        "duration_ms": duration_ms,
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    })


class FakeRunner:
    """Stands in for subprocess.run; returns canned claude JSON and records calls.

    ``responses`` items are either result strings (wrapped with claude_json) or
    full stdout strings already in claude JSON form (pass via claude_json()).
    """

    def __init__(self, responses: list[str] | None = None, returncode: int = 0,
                 stderr: str = "") -> None:
        self.responses = list(responses or ["OK"])
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[dict[str, Any]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append({"cmd": cmd, **kwargs})
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        stdout = item if item.lstrip().startswith('{"type"') else claude_json(item)
        return subprocess.CompletedProcess(cmd, self.returncode, stdout, self.stderr)
