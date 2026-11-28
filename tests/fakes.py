"""Offline test doubles. Never call real claude or the network in tests."""

from __future__ import annotations

import json
import subprocess
from typing import Any, Callable

# ---- HTTP ------------------------------------------------------------------


class FakeResponse:
    """Minimal stand-in for requests.Response."""

    def __init__(self, status_code: int = 200, text: str = "",
                 headers: dict[str, str] | None = None, url: str = "") -> None:
        self.status_code = status_code
        self.text = text
        self.headers = dict(headers or {})
        self.url = url

    def json(self) -> Any:
        return json.loads(self.text)


Route = FakeResponse | Callable[[str, dict[str, str]], FakeResponse]


class FakeSession:
    """Stands in for requests.Session: routes URLs to canned responses, records calls.

    Unrouted URLs return 404. ``calls`` holds (url, headers) for every request.
    """

    def __init__(self, routes: dict[str, Route] | None = None) -> None:
        self.routes: dict[str, Route] = dict(routes or {})
        self.headers: dict[str, str] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(self, url: str, headers: dict[str, str] | None = None, **kwargs: Any) -> FakeResponse:
        sent = {**self.headers, **(headers or {})}
        self.calls.append((url, sent))
        route = self.routes.get(url)
        if route is None:
            return FakeResponse(404, "not found", url=url)
        resp = route(url, sent) if callable(route) else route
        resp.url = resp.url or url
        return resp

    def urls(self) -> list[str]:
        return [u for u, _ in self.calls]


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


class FakeLLM:
    """A real cieea.llm.LLM wired to a FakeRunner: canned replies, real cache and usage log.

    ``responses`` are reply strings (JSON text for structured calls). ``calls``
    lists the prompts actually sent to the (fake) model, i.e. cache misses.
    """

    def __init__(self, conn: Any, cfg: Any, responses: list[str], workdir: Any = None) -> None:
        from cieea.llm import LLM

        self.runner = FakeRunner(responses)
        self.llm = LLM(conn, cfg, self.runner, workdir=workdir)

    @property
    def calls(self) -> list[str]:
        return [c["input"] for c in self.runner.calls]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.llm, name)
