"""Configuration loading: config.yaml (or the example) plus secrets from .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class LLMConfig:
    mode: str = "claude_code"
    timeout_s: int = 300
    max_prompt_chars: int = 60000
    manual_poll_s: float = 2.0
    models: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GithubConfig:
    token_env: str = "GITHUB_TOKEN"


@dataclass(frozen=True)
class WebConfig:
    user_agent: str = "CIEEA/0.1"
    delay_s: float = 1.0


@dataclass(frozen=True)
class NetworkingConfig:
    school: str | None = None


@dataclass(frozen=True)
class PathsConfig:
    db: Path
    runs: Path


@dataclass(frozen=True)
class Config:
    llm: LLMConfig
    github: GithubConfig
    web: WebConfig
    paths: PathsConfig
    root: Path
    networking: NetworkingConfig = field(default_factory=NetworkingConfig)


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines from ``path`` into os.environ without overriding existing vars."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def get_secret(name: str) -> str | None:
    """Return a secret from the environment (after .env loading), or None."""
    return os.environ.get(name) or None


def load_config(path: str | Path | None = None, root: str | Path | None = None) -> Config:
    """Load config from ``path``, else root/config.yaml, else root/config.example.yaml.

    Also loads root/.env into the environment. Relative paths resolve against root.
    """
    root = Path(root) if root else Path.cwd()
    if path:
        cfg_path = Path(path)
    elif (root / "config.yaml").is_file():
        cfg_path = root / "config.yaml"
    else:
        cfg_path = root / "config.example.yaml"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"No config found: {cfg_path}")
    load_dotenv(root / ".env")

    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    llm = data.get("llm") or {}
    paths = data.get("paths") or {}
    return Config(
        llm=LLMConfig(
            mode=llm.get("mode", "claude_code"),
            timeout_s=int(llm.get("timeout_s", 300)),
            max_prompt_chars=int(llm.get("max_prompt_chars", 60000)),
            manual_poll_s=float(llm.get("manual_poll_s", 2.0)),
            models=dict(llm.get("models") or {}),
        ),
        github=GithubConfig(**(data.get("github") or {})),
        web=WebConfig(**(data.get("web") or {})),
        paths=PathsConfig(
            db=root / paths.get("db", "cieea.db"),
            runs=root / paths.get("runs", "runs"),
        ),
        root=root,
        networking=NetworkingConfig(**(data.get("networking") or {})),
    )
