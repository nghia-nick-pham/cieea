"""Phase 1 inputs: pasted job postings and the master resume."""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path

import yaml

from cieea import db
from cieea.llm import LLM
from cieea.prompts import IMPORT_RESUME, PARSE_JOB
from cieea.schemas import JobPosting, MasterResume

log = logging.getLogger(__name__)

MAX_JOB_CHARS = 15000
_DATE = re.compile(r"^(\d{4}-(0[1-9]|1[0-2])|present)$", re.IGNORECASE)
_COMMENT = re.compile(r"(?<!\\)((?:\\\\)*)%.*$", re.MULTILINE)
_BEGIN_DOC = re.compile(r"\\begin\{document\}")
_END_DOC = re.compile(r"\\end\{document\}")


# ---- job postings ----------------------------------------------------------

def clean_job_text(text: str, limit: int = MAX_JOB_CHARS) -> str:
    """Normalise whitespace, drop repeated non-empty lines, collapse blanks, cap length."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line:
            if out and out[-1]:
                out.append("")
            continue
        if line in seen:
            continue
        seen.add(line)
        out.append(line)
    return "\n".join(out).strip()[:limit].rstrip()


def slugify(*parts: str | None) -> str:
    """Kebab-case the non-empty parts, e.g. ('Acme Inc', 'Sr. Engineer') -> 'acme-inc-sr-engineer'."""
    joined = " ".join(p for p in parts if p)
    slug = re.sub(r"[^a-z0-9]+", "-", joined.lower()).strip("-")
    return slug or "job"


def add_job(conn: sqlite3.Connection, llm: LLM, path: str | Path, url: str | None = None) -> str:
    """Parse a pasted posting with one LLM call, store it as a 'job' artifact; return the slug."""
    text = clean_job_text(Path(path).read_text(encoding="utf-8"))
    if not text:
        raise ValueError(f"{path} is empty")
    posting = llm.structured("extract", PARSE_JOB.format(text=text), JobPosting)
    if url:
        posting = posting.model_copy(update={"url": url})
    slug = slugify(posting.company or "unknown", posting.title)
    job_id = db.upsert_job(conn, slug, posting.title, posting.company, posting.url)
    version = db.save_artifact(conn, job_id, "job", posting)
    log.info("Saved job %s (artifact version %d)", slug, version)
    return slug


def get_job(conn: sqlite3.Connection, slug: str) -> JobPosting:
    """Return the latest parsed posting for ``slug``; raise KeyError if missing."""
    row = conn.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()
    posting = db.latest_artifact(conn, row[0], "job", JobPosting) if row else None
    if posting is None:
        raise KeyError(f"no job artifact for slug {slug!r}")
    return posting


def render_job_md(posting: JobPosting) -> str:
    """Render a posting as Markdown for human review."""
    lines = [f"# {posting.title}" + (f" - {posting.company}" if posting.company else ""), ""]
    for label, value in (
        ("Location", posting.location), ("Seniority", posting.seniority),
        ("URL", posting.url), ("Company website", posting.company_website),
    ):
        if value:
            lines.append(f"- **{label}:** {value}")
    if posting.tech_stack:
        lines.append(f"- **Tech stack:** {', '.join(posting.tech_stack)}")
    if posting.summary:
        lines += ["", "## Summary", "", posting.summary]
    if posting.responsibilities:
        lines += ["", "## Responsibilities", ""]
        lines += [f"- {r}" for r in posting.responsibilities]
    for heading, must in (("Must have", True), ("Nice to have", False)):
        reqs = [r for r in posting.requirements if r.must_have is must]
        if not reqs:
            continue
        lines += ["", f"## {heading}", ""]
        for r in reqs:
            kw = f" `{', '.join(r.keywords)}`" if r.keywords else ""
            lines.append(f"- [{r.kind}] {r.text}{kw}")
    return "\n".join(lines) + "\n"


# ---- master resume ---------------------------------------------------------

def strip_tex(tex: str) -> str:
    """Remove LaTeX comments (unescaped %), the preamble and anything after \\end{document}."""
    tex = _COMMENT.sub(r"\1", tex)
    begin = _BEGIN_DOC.search(tex)
    if begin:
        tex = tex[begin.end():]
    end = _END_DOC.search(tex)
    if end:
        tex = tex[:end.start()]
    lines = [line.rstrip() for line in tex.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def import_resume(
    llm: LLM, tex_path: str | Path, out_path: str | Path, force: bool = False
) -> MasterResume:
    """Convert a .tex resume to master YAML with one LLM call; refuse to overwrite unless force."""
    out = Path(out_path)
    if out.exists() and not force:
        raise FileExistsError(f"{out} exists; use --force to overwrite")
    body = strip_tex(Path(tex_path).read_text(encoding="utf-8"))
    if not body:
        raise ValueError(f"{tex_path} has no document body")
    master = llm.structured("extract", IMPORT_RESUME.format(tex=body), MasterResume)
    save_master(master, out)
    return master


def save_master(master: MasterResume, path: str | Path) -> None:
    """Write ``master`` as human-editable YAML."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = master.model_dump(mode="json")
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100),
                    encoding="utf-8")


def load_master(path: str | Path) -> MasterResume:
    """Load and schema-validate the master resume YAML."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return MasterResume.model_validate(data)


def validate_master(m: MasterResume) -> list[str]:
    """Return problems: duplicate ids, bullet ids not under their entry, empty bullets, bad dates."""
    problems: list[str] = []
    seen: set[str] = set()
    for entry in m.entries():
        if entry.id in seen:
            problems.append(f"duplicate id {entry.id}")
        seen.add(entry.id)
        for field in ("start", "end"):
            value = getattr(entry, field)
            if value is not None and not _DATE.match(value):
                problems.append(f"{entry.id}: {field} {value!r} is not YYYY-MM or 'present'")
        for b in entry.bullets:
            if b.id in seen:
                problems.append(f"duplicate id {b.id}")
            seen.add(b.id)
            if not b.id.startswith(f"{entry.id}."):
                problems.append(f"bullet {b.id} does not start with its entry id {entry.id}.")
            if not b.text.strip():
                problems.append(f"bullet {b.id} is empty")
    return problems
