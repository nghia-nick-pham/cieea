"""SQLite schema (PRAGMA user_version migrations) and small helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# Ordered migrations. Never edit a released one; append a new one instead.
MIGRATIONS: list[str] = [
    # migration 1 (Phase 0)
    """
CREATE TABLE jobs (
  id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL,
  title TEXT, company TEXT, url TEXT,
  status TEXT DEFAULT 'new', created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE artifacts (               -- every step's JSON output
  id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id),
  kind TEXT NOT NULL,                  -- 'job', 'research', 'gaps', 'resume', ...
  version INTEGER NOT NULL, data TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(job_id, kind, version));
CREATE TABLE llm_cache (
  key TEXT PRIMARY KEY,                -- sha256(model|system|prompt)
  model TEXT, response TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE usage (
  id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  task TEXT, model TEXT, cache_hit INTEGER,
  input_tokens INTEGER, output_tokens INTEGER, duration_ms INTEGER, prompt_chars INTEGER);
""",
    # migration 2 (Phase 2)
    """
CREATE TABLE http_cache (
  url TEXT PRIMARY KEY, status INTEGER, etag TEXT, last_modified TEXT,
  headers TEXT, body TEXT, fetched_at TEXT);
CREATE TABLE companies (
  id INTEGER PRIMARY KEY, name TEXT UNIQUE, website TEXT,
  github_orgs TEXT, profile TEXT, updated_at TEXT);
CREATE TABLE repos (
  full_name TEXT PRIMARY KEY, company_id INTEGER REFERENCES companies(id),
  evidence TEXT, scanned_at TEXT);
""",
    # migration 3 (Phase 5)
    """
CREATE TABLE applications (
  id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id),
  channel TEXT CHECK (channel IN ('company_site','linkedin','indeed','referral','other')),
  applied_on TEXT, status TEXT DEFAULT 'applied',  -- applied|screen|interview|offer|rejected|withdrawn
  follow_up_on TEXT, resume_version INTEGER, notes TEXT);
""",
    # migration 4 (Phase 6)
    """
CREATE TABLE contacts (
  id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id),
  category TEXT, who TEXT, why TEXT, find_url TEXT, note_draft TEXT,
  status TEXT DEFAULT 'to_contact',   -- to_contact|requested|connected|replied|referred
  next_action_on TEXT, notes TEXT);
""",
]


def connect(path: str | Path) -> sqlite3.Connection:
    """Open the database with foreign keys and WAL enabled."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    """Return the current PRAGMA user_version."""
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations atomically; return the resulting schema version."""
    current = schema_version(conn)
    for number, sql in enumerate(MIGRATIONS, start=1):
        if number <= current:
            continue
        conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version={number};\nCOMMIT;")
    return schema_version(conn)


def upsert_job(
    conn: sqlite3.Connection,
    slug: str,
    title: str | None = None,
    company: str | None = None,
    url: str | None = None,
) -> int:
    """Insert or update a job by slug (None keeps existing values); return its id."""
    with conn:
        conn.execute(
            """INSERT INTO jobs (slug, title, company, url) VALUES (?, ?, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET
                 title = COALESCE(excluded.title, title),
                 company = COALESCE(excluded.company, company),
                 url = COALESCE(excluded.url, url)""",
            (slug, title, company, url),
        )
    return conn.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()[0]


def save_artifact(conn: sqlite3.Connection, job_id: int, kind: str, model: BaseModel) -> int:
    """Store ``model`` as the next version of (job_id, kind); return that version."""
    with conn:
        version = conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM artifacts WHERE job_id = ? AND kind = ?",
            (job_id, kind),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO artifacts (job_id, kind, version, data) VALUES (?, ?, ?, ?)",
            (job_id, kind, version, model.model_dump_json()),
        )
    return version


def latest_artifact(conn: sqlite3.Connection, job_id: int, kind: str, schema: type[T]) -> T | None:
    """Return the highest-version artifact for (job_id, kind) parsed as ``schema``, or None."""
    row = conn.execute(
        "SELECT data FROM artifacts WHERE job_id = ? AND kind = ? ORDER BY version DESC LIMIT 1",
        (job_id, kind),
    ).fetchone()
    return schema.model_validate_json(row[0]) if row else None
