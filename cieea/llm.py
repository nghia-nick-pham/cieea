"""The only gateway to Claude: headless `claude -p`, SQLite cache, usage log."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from cieea.config import Config

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

SYSTEM = "You are a precise assistant. Answer concisely."
DEFAULT_WORKDIR = Path.home() / ".cache" / "cieea" / "claude-cwd"
_TAIL = 1500
_FENCE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """Raised when a model call fails, is refused, or returns unusable output."""


def extract_json(text: str) -> Any:
    """Return the first JSON object in ``text``, preferring a ``` fenced block."""
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    decoder = json.JSONDecoder()
    for chunk in candidates:
        start = chunk.find("{")
        while start != -1:
            try:
                obj, _ = decoder.raw_decode(chunk, start)
                return obj
            except json.JSONDecodeError:
                start = chunk.find("{", start + 1)
    raise ValueError("no JSON object found in reply")


class LLM:
    """Cached, logged access to Claude Code (or manual copy/paste mode)."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        cfg: Config,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        *,
        workdir: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.conn = conn
        self.cfg = cfg
        self.runner = runner
        self.workdir = Path(workdir) if workdir else DEFAULT_WORKDIR
        self.sleep = sleep

    # ---- public API -------------------------------------------------------

    def complete(self, task: str, prompt: str, system: str = SYSTEM) -> str:
        """Return Claude's text answer for ``prompt``, using the cache when possible."""
        model = self._model(task)
        self._guard(prompt, system)
        key = self._key(model, system, prompt)
        cached = self._cache_get(key)
        if cached is not None:
            self._log_usage(task, model, 1, None, None, 0, len(prompt))
            return cached
        text = self._raw(task, model, system, prompt)
        self._cache_put(key, model, text)
        return text

    def structured(self, task: str, prompt: str, schema: type[T], system: str = SYSTEM) -> T:
        """Return a validated ``schema`` instance; retries once on invalid JSON."""
        model = self._model(task)
        full = (
            f"{prompt}\n\nJSON schema:\n{json.dumps(schema.model_json_schema())}\n"
            "Return only JSON matching this schema, no prose."
        )
        self._guard(full, system)
        key = self._key(model, system, full)
        cached = self._cache_get(key)
        if cached is not None:
            try:
                result = schema.model_validate(extract_json(cached))
                self._log_usage(task, model, 1, None, None, 0, len(full))
                return result
            except (ValueError, ValidationError):
                log.warning("Ignoring invalid cached answer for %s", key[:12])

        reply = self._raw(task, model, system, full)
        try:
            result = schema.model_validate(extract_json(reply))
        except (ValueError, ValidationError) as err:
            log.warning("Invalid JSON from %s, retrying once: %s", model, str(err)[:200])
            retry = (
                f"{full}\n\nYour previous reply was:\n{reply[:4000]}\n\n"
                f"It was invalid: {str(err)[:2000]}\nFix it. Return only JSON."
            )
            self._guard(retry, system)
            reply = self._raw(task, model, system, retry)
            try:
                result = schema.model_validate(extract_json(reply))
            except (ValueError, ValidationError) as err2:
                raise LLMError(f"invalid JSON after retry: {err2}"[:_TAIL]) from err2
        self._cache_put(key, model, reply)
        return result

    # ---- internals --------------------------------------------------------

    def _model(self, task: str) -> str:
        try:
            return self.cfg.llm.models[task]
        except KeyError:
            raise LLMError(f"no model configured for task {task!r}") from None

    def _guard(self, prompt: str, system: str) -> None:
        size = len(prompt) + len(system)
        limit = self.cfg.llm.max_prompt_chars
        if size > limit:
            raise LLMError(f"prompt is {size} chars, over llm.max_prompt_chars={limit}")

    @staticmethod
    def _key(model: str, system: str, prompt: str) -> str:
        return hashlib.sha256(f"{model}|{system}|{prompt}".encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> str | None:
        row = self.conn.execute("SELECT response FROM llm_cache WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def _cache_put(self, key: str, model: str, response: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO llm_cache (key, model, response) VALUES (?, ?, ?)",
                (key, model, response),
            )

    def _log_usage(
        self,
        task: str,
        model: str,
        cache_hit: int,
        input_tokens: int | None,
        output_tokens: int | None,
        duration_ms: int | None,
        prompt_chars: int,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO usage (task, model, cache_hit, input_tokens, output_tokens,
                   duration_ms, prompt_chars) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (task, model, cache_hit, input_tokens, output_tokens, duration_ms, prompt_chars),
            )

    def _raw(self, task: str, model: str, system: str, prompt: str) -> str:
        """Make one uncached call and log it."""
        start = time.monotonic()
        if self.cfg.llm.mode == "manual":
            text, usage = self._run_manual(system, prompt), {}
        elif self.cfg.llm.mode == "claude_code":
            text, usage = self._run_claude(model, system, prompt)
        else:
            raise LLMError(f"unknown llm.mode {self.cfg.llm.mode!r}")
        duration = usage.get("duration_ms") or int((time.monotonic() - start) * 1000)
        self._log_usage(
            task, model, 0, usage.get("input_tokens"), usage.get("output_tokens"),
            duration, len(prompt),
        )
        return text

    def _run_claude(self, model: str, system: str, prompt: str) -> tuple[str, dict]:
        cmd = [
            shutil.which("claude") or "claude",
            "-p", "--output-format", "json",
            "--model", model,
            "--system-prompt", system,
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--no-session-persistence",
        ]
        env = {k: v for k, v in os.environ.items() if k.upper() != "ANTHROPIC_API_KEY"}
        self.workdir.mkdir(parents=True, exist_ok=True)
        try:
            proc = self.runner(
                cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                cwd=str(self.workdir), env=env, timeout=self.cfg.llm.timeout_s,
            )
        except subprocess.TimeoutExpired as err:
            raise LLMError(f"claude timed out after {self.cfg.llm.timeout_s}s") from err
        except FileNotFoundError as err:
            raise LLMError("claude CLI not found on PATH") from err

        stderr_tail = (proc.stderr or "")[-_TAIL:]
        try:
            data = json.loads(proc.stdout or "")
        except json.JSONDecodeError:
            raise LLMError(
                f"claude exited {proc.returncode} with non-JSON output; "
                f"stdout: {(proc.stdout or '')[-500:]!r} stderr: {stderr_tail}"
            ) from None
        if data.get("is_error") or proc.returncode != 0:
            raise LLMError(
                f"claude error (exit {proc.returncode}): "
                f"{str(data.get('result', ''))[-_TAIL:]} stderr: {stderr_tail}"
            )
        u = data.get("usage") or {}
        input_tokens = sum(
            int(u.get(k) or 0)
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        ) if u else None
        usage = {
            "input_tokens": input_tokens,
            "output_tokens": u.get("output_tokens"),
            "duration_ms": data.get("duration_ms"),
        }
        return str(data.get("result", "")), usage

    def _run_manual(self, system: str, prompt: str) -> str:
        folder = self.cfg.paths.runs / "_manual"
        folder.mkdir(parents=True, exist_ok=True)
        n = 1
        while (folder / f"prompt_{n:03d}.md").exists():
            n += 1
        prompt_file = folder / f"prompt_{n:03d}.md"
        answer_file = folder / f"answer_{n:03d}.md"
        prompt_file.write_text(f"<!-- system -->\n{system}\n\n<!-- prompt -->\n{prompt}\n",
                               encoding="utf-8")
        log.info("Manual mode: paste %s into a chat app, save the reply to %s",
                 prompt_file, answer_file)
        while True:
            if answer_file.is_file():
                text = answer_file.read_text(encoding="utf-8").strip()
                if text:
                    return text
            self.sleep(self.cfg.llm.manual_poll_s)
