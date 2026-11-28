"""Phase 0 tests: config, migrations, artifacts, LLM gateway. Offline only."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from pydantic import BaseModel

from cieea import cli, db
from cieea.config import load_config, load_dotenv
from cieea.llm import LLM, LLMError, extract_json
from fakes import FakeRunner, claude_json

REPO = Path(__file__).resolve().parents[1]


class Answer(BaseModel):
    word: str
    count: int


@pytest.fixture
def cfg(tmp_path):
    shutil.copy(REPO / "config.example.yaml", tmp_path / "config.example.yaml")
    return load_config(root=tmp_path)


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.paths.db)
    db.migrate(c)
    yield c
    c.close()


def make_llm(conn, cfg, tmp_path, runner, **kw):
    return LLM(conn, cfg, runner, workdir=tmp_path / "claude-cwd", **kw)


def usage_rows(conn):
    return conn.execute("SELECT * FROM usage ORDER BY id").fetchall()


# ---- config ----------------------------------------------------------------

def test_config_loads_example_and_resolves_paths(cfg, tmp_path):
    assert cfg.llm.models["extract"] == "haiku"
    assert cfg.llm.max_prompt_chars == 60000
    assert cfg.paths.db == tmp_path / "cieea.db"


def test_dotenv_parsing_does_not_override_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CIEEA_KEEP", "real")
    monkeypatch.delenv("CIEEA_NEW", raising=False)
    monkeypatch.delenv("CIEEA_EXP", raising=False)
    (tmp_path / ".env").write_text(
        "# comment\n\nCIEEA_KEEP=fromfile\nCIEEA_NEW=\"quoted value\"\nexport CIEEA_EXP=1\n",
        encoding="utf-8",
    )
    load_dotenv(tmp_path / ".env")
    assert os.environ["CIEEA_KEEP"] == "real"
    assert os.environ["CIEEA_NEW"] == "quoted value"
    assert os.environ["CIEEA_EXP"] == "1"


# ---- db --------------------------------------------------------------------

def test_migrations_idempotent(cfg, conn):
    assert db.migrate(conn) == len(db.MIGRATIONS)
    assert db.migrate(conn) == len(db.MIGRATIONS)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "artifacts", "llm_cache", "usage"} <= tables
    assert cli.main(["--config", str(cfg.root / "config.example.yaml"), "init-db"]) == 0


def test_upsert_job_and_artifact_versions(conn):
    job_id = db.upsert_job(conn, "acme-backend", title="Backend", company="Acme")
    assert db.upsert_job(conn, "acme-backend", url="https://x") == job_id
    row = conn.execute("SELECT title, url FROM jobs WHERE id=?", (job_id,)).fetchone()
    assert tuple(row) == ("Backend", "https://x")

    assert db.latest_artifact(conn, job_id, "job", Answer) is None
    assert db.save_artifact(conn, job_id, "job", Answer(word="a", count=1)) == 1
    assert db.save_artifact(conn, job_id, "job", Answer(word="b", count=2)) == 2
    assert db.save_artifact(conn, job_id, "gaps", Answer(word="c", count=3)) == 1
    assert db.latest_artifact(conn, job_id, "job", Answer) == Answer(word="b", count=2)


# ---- llm: complete ---------------------------------------------------------

def test_cache_hit(conn, cfg, tmp_path):
    runner = FakeRunner(["OK"])
    llm = make_llm(conn, cfg, tmp_path, runner)
    assert llm.complete("extract", "Reply with the word OK") == "OK"
    assert llm.complete("extract", "Reply with the word OK") == "OK"
    assert len(runner.calls) == 1
    assert [r["cache_hit"] for r in usage_rows(conn)] == [0, 1]


def test_usage_logging_and_model_per_task(conn, cfg, tmp_path):
    runner = FakeRunner([claude_json("hi", input_tokens=42, output_tokens=7, duration_ms=900)])
    llm = make_llm(conn, cfg, tmp_path, runner)
    llm.complete("extract", "p1")
    llm.complete("write", "p2")
    rows = usage_rows(conn)
    assert (rows[0]["task"], rows[0]["model"]) == ("extract", "haiku")
    assert (rows[0]["input_tokens"], rows[0]["output_tokens"]) == (42, 7)
    assert rows[0]["duration_ms"] == 900 and rows[0]["prompt_chars"] == 2
    assert rows[1]["model"] == "sonnet"
    cmd = runner.calls[1]["cmd"]
    assert cmd[cmd.index("--model") + 1] == "sonnet"


def test_api_key_stripped_and_command_shape(conn, cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    runner = FakeRunner(["OK"])
    llm = make_llm(conn, cfg, tmp_path, runner)
    llm.complete("extract", "secret prompt text")
    call = runner.calls[0]
    assert "ANTHROPIC_API_KEY" not in call["env"]
    assert call["input"] == "secret prompt text"
    assert "secret prompt text" not in call["cmd"]
    assert Path(call["cwd"]) == tmp_path / "claude-cwd"
    assert call["timeout"] == cfg.llm.timeout_s
    cmd = call["cmd"]
    assert cmd[1:4] == ["-p", "--output-format", "json"]
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd


def test_prompt_size_guard(conn, cfg, tmp_path):
    runner = FakeRunner(["OK"])
    llm = make_llm(conn, cfg, tmp_path, runner)
    with pytest.raises(LLMError, match="max_prompt_chars"):
        llm.complete("extract", "x" * (cfg.llm.max_prompt_chars + 1))
    assert runner.calls == []


def test_is_error_raises_with_stderr_tail(conn, cfg, tmp_path):
    runner = FakeRunner([claude_json("usage limit reached", is_error=True)], stderr="boom")
    llm = make_llm(conn, cfg, tmp_path, runner)
    with pytest.raises(LLMError, match="boom"):
        llm.complete("extract", "p")
    assert conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 0


def test_unknown_task_rejected(conn, cfg, tmp_path):
    with pytest.raises(LLMError, match="no model"):
        make_llm(conn, cfg, tmp_path, FakeRunner()).complete("nope", "p")


# ---- llm: structured -------------------------------------------------------

def test_extract_json_handles_fences_and_prose():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": {"b": 2}} hope that helps {"c": 3}') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_structured_retries_on_invalid_json(conn, cfg, tmp_path):
    runner = FakeRunner(["not json at all", '```json\n{"word": "OK", "count": 2}\n```'])
    llm = make_llm(conn, cfg, tmp_path, runner)
    result = llm.structured("extract", "Give me a word", Answer)
    assert result == Answer(word="OK", count=2)
    assert len(runner.calls) == 2
    assert "invalid" in runner.calls[1]["input"] and "not json at all" in runner.calls[1]["input"]
    assert "Return only JSON" in runner.calls[0]["input"]
    assert conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 1

    assert llm.structured("extract", "Give me a word", Answer) == result
    assert len(runner.calls) == 2
    assert [r["cache_hit"] for r in usage_rows(conn)] == [0, 0, 1]


def test_structured_fails_after_one_retry_and_caches_nothing(conn, cfg, tmp_path):
    runner = FakeRunner(['{"word": "OK"}', "still bad"])
    llm = make_llm(conn, cfg, tmp_path, runner)
    with pytest.raises(LLMError, match="after retry"):
        llm.structured("extract", "Give me a word", Answer)
    assert len(runner.calls) == 2
    assert conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 0


# ---- llm: manual mode ------------------------------------------------------

def test_manual_mode_reads_answer_file(conn, cfg, tmp_path):
    from dataclasses import replace

    manual = replace(cfg, llm=replace(cfg.llm, mode="manual"))
    folder = manual.paths.runs / "_manual"
    folder.mkdir(parents=True)
    sleeps = []

    def fake_sleep(s):
        sleeps.append(s)
        (folder / "answer_001.md").write_text("pasted reply\n", encoding="utf-8")

    runner = FakeRunner()
    llm = make_llm(conn, manual, tmp_path, runner, sleep=fake_sleep)
    assert llm.complete("write", "hello") == "pasted reply"
    assert "hello" in (folder / "prompt_001.md").read_text(encoding="utf-8")
    assert runner.calls == [] and len(sleeps) == 1
    row = usage_rows(conn)[0]
    assert row["cache_hit"] == 0 and row["input_tokens"] is None
