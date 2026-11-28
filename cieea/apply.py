"""Phase 5: application packet (packet.md, renamed PDFs) and the application tracker.

Everything here is deterministic except the optional screening answers (one
``write`` call). Nothing here fills in or submits forms or contacts any site.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import shutil
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml
from pydantic import ValidationError

from cieea import db, documents, inputs
from cieea.config import Config
from cieea.llm import LLM
from cieea.prompts import SCREENING
from cieea.schemas import (
    CoverLetter, GapReport, JobPosting, MasterResume, Packet, Profile, ScreeningAnswer,
    ScreeningAnswers, TailoredResume,
)

log = logging.getLogger(__name__)

CHANNELS = ("company_site", "linkedin", "indeed", "referral", "other")
STATUSES = ("applied", "screen", "interview", "offer", "rejected", "withdrawn")
FOLLOW_UP_DAYS = 7
MAX_ANSWER_WORDS = 120
WHY_SENTENCES = 3
LEFT = "LEFT FOR YOU"
CHECKLIST = (
    "PDF opens", "Resume is one page", "Filename is First_Last_Resume_Company.pdf",
    "Cover letter uploaded", "Answers reviewed", "Submitted",
    "Confirmation email saved",
)

# ---- ATS detection and channel ---------------------------------------------

# (ats name, exact hosts, host suffixes)
ATS_HOSTS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("greenhouse", ("boards.greenhouse.io", "job-boards.greenhouse.io"), (".greenhouse.io",)),
    ("lever", ("jobs.lever.co",), ()),
    ("workday", ("myworkdayjobs.com",), (".myworkdayjobs.com",)),
    ("ashby", ("jobs.ashbyhq.com",), ()),
    ("smartrecruiters", ("smartrecruiters.com",), (".smartrecruiters.com",)),
)
ATS_LABELS = {"greenhouse": "Greenhouse", "lever": "Lever", "workday": "Workday",
              "ashby": "Ashby", "smartrecruiters": "SmartRecruiters"}
_BOARDS = {"linkedin": "LinkedIn", "indeed": "Indeed"}


def _host(url: str | None) -> str:
    if not url:
        return ""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    return (parsed.hostname or "").lower()


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def detect_ats(url: str | None) -> str | None:
    """Return the applicant tracking system a posting URL is hosted on, or None."""
    host = _host(url)
    for name, exact, suffixes in ATS_HOSTS:
        if host in exact or any(host.endswith(s) for s in suffixes):
            return name
    return None


def _board(url: str | None) -> str | None:
    host = _host(url)
    for channel in _BOARDS:
        if _host_is(host, f"{channel}.com"):
            return channel
    return None


def recommend_channel(job: JobPosting, ats: str | None) -> tuple[str, str]:
    """Pick a channel (company system > LinkedIn > Indeed) and a one-line reason."""
    if ats:
        return "company_site", (f"The posting is on {ATS_LABELS.get(ats, ats)}, the company's own "
                                "applicant tracking system; apply there directly.")
    board = _board(job.url)
    if board and job.company_website:
        return "company_site", (f"Look for this role on the careers page of {job.company_website} "
                                f"first; apply on {_BOARDS[board]} only if it is not listed.")
    if board:
        return board, (f"No company application system is known; apply on {_BOARDS[board]}, "
                       "where the posting was found.")
    if job.url:
        return "company_site", "The posting URL is not a job board; apply on the company's site."
    return "other", "No posting URL is stored; find the company's careers page and apply there."


# ---- keyword coverage ------------------------------------------------------

_LINEBREAK = re.compile(r"\\\\(?:\[[^\]]*\])?")
_WORDS = {r"\textbackslash{}": "\\", r"\textasciitilde{}": "~",
          r"\textasciicircum{}": "^", r"\textbar{}": "|"}
_ESCAPED = re.compile(r"\\([&%$#_{}])")
_COMMAND = re.compile(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?")
_BRACE_KEEP = {"{": "\x00", "}": "\x01"}


def strip_latex(tex: str) -> str:
    """Plain text of a LaTeX document: no preamble, comments, commands or braces."""
    text = _LINEBREAK.sub(" ", inputs.strip_tex(tex))
    for word, char in _WORDS.items():
        text = text.replace(word, char)
    text = _ESCAPED.sub(lambda m: _BRACE_KEEP.get(m.group(1), m.group(1)), text)
    text = _COMMAND.sub("", text)
    text = text.replace("{", "").replace("}", "")
    text = text.replace("\x00", "{").replace("\x01", "}").replace("--", "-")
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Coverage:
    """Which keywords appear verbatim (case-insensitive) in the resume text."""

    found: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def ratio(self) -> str:
        """``found/total``, e.g. ``11/13``."""
        return f"{len(self.found)}/{len(self.found) + len(self.missing)}"


def _keyword_re(keyword: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(w) for w in keyword.split())
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


def keyword_coverage(resume_tex: str, keywords: list[str]) -> Coverage:
    """Report which ``keywords`` appear in ``resume_tex`` after stripping LaTeX."""
    text = strip_latex(resume_tex)
    cov = Coverage()
    for kw in dict.fromkeys(k.strip() for k in keywords if k.strip()):
        (cov.found if _keyword_re(kw).search(text) else cov.missing).append(kw)
    return cov


# ---- profile and screening answers -----------------------------------------


def load_profile(path: str | Path) -> Profile:
    """Load data/profile.yaml; a missing file gives an empty Profile (nothing is invented)."""
    path = Path(path)
    if not path.is_file():
        log.warning("%s not found; every profile field is left for you", path)
        return Profile()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Profile.model_validate(data)


# (pattern, profile field or None = always left for the user); first match wins.
_SENSITIVE: tuple[tuple[re.Pattern[str], str | None], ...] = tuple(
    (re.compile(p, re.IGNORECASE), f) for p, f in (
        (r"salary|compensation|pay (?:range|expectations?)|desired pay|expected pay",
         "salary_expectation"),
        (r"sponsor|visa|h-?1b", "needs_sponsorship"),
        (r"authori[sz]ed to work|work authori[sz]ation|eligible to work|right to work",
         "work_authorization"),
        (r"start date|when can you start|notice period|earliest start|available to start",
         "earliest_start"),
        (r"relocat", "relocation"),
        (r"gender|\brace\b|racial|ethnic|hispanic|latin[oax]|veteran|disabilit|pronoun|"
         r"sexual orientation|lgbt|\bage\b|date of birth", None),
    )
)


def sensitive_field(question: str) -> tuple[bool, str | None]:
    """(is_sensitive, profile field that answers it or None)."""
    for pattern, name in _SENSITIVE:
        if pattern.search(question):
            return True, name
    return False, None


def profile_value(profile: Profile, name: str) -> str | None:
    """The user's own value for a profile field as text, or None if unset."""
    value = getattr(profile, name)
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return value or None


def _sensitive_answer(profile: Profile, name: str | None) -> str:
    if name is None:
        return f"{LEFT}: voluntary self-identification; answer it yourself."
    value = profile_value(profile, name)
    return value if value is not None else f"{LEFT}: set {name} in data/profile.yaml or answer it yourself."


def _truncate(text: str, limit: int = MAX_ANSWER_WORDS) -> tuple[str, bool]:
    words = text.split()
    return (" ".join(words[:limit]), True) if len(words) > limit else (text.strip(), False)


def _norm_q(q: str) -> str:
    return re.sub(r"\W+", " ", q).strip().lower()


def screening_answers(llm: LLM | None, questions: list[str], tailored: TailoredResume | None,
                      profile: Profile, master: MasterResume | None = None
                      ) -> tuple[list[ScreeningAnswer], list[str]]:
    """Answer screening questions: sensitive ones from the profile only, the rest in one call.

    Returns answers in question order plus warnings. At most one ``write`` call;
    none if every question is sensitive. Answers are capped at 120 words.
    """
    questions = [q.strip() for q in questions if q.strip()]
    answers: dict[int, str] = {}
    ask: list[int] = []
    for i, q in enumerate(questions):
        sensitive, name = sensitive_field(q)
        if sensitive:
            answers[i] = _sensitive_answer(profile, name)
        else:
            ask.append(i)
    warnings: list[str] = []
    resume = documents.resume_text(tailored or TailoredResume(), master or MasterResume(name=""))
    if ask and llm is None:
        warnings.append("no LLM available; non-sensitive questions left for you")
    elif ask:
        prompt = SCREENING.format(
            max_words=MAX_ANSWER_WORDS,
            questions=json.dumps([questions[i] for i in ask], ensure_ascii=False),
            profile=json.dumps({"links": profile.links}, ensure_ascii=False),
            resume=resume or "(none)",
        )
        reply = llm.structured("write", prompt, ScreeningAnswers).answers
        by_text = {_norm_q(a.question): a.answer for a in reply}
        known = documents.numbers(resume + "\n" + json.dumps(profile.model_dump()))
        for n, i in enumerate(ask):
            text = by_text.get(_norm_q(questions[i]))
            if text is None and len(reply) == len(ask):
                text = reply[n].answer
            if not text:
                warnings.append(f"no draft answer for: {questions[i]}")
                answers[i] = f"{LEFT}: no draft answer was returned."
                continue
            text, cut = _truncate(text)
            if cut:
                warnings.append(f"answer truncated to {MAX_ANSWER_WORDS} words: {questions[i]}")
            new = documents.numbers(text) - known
            if new:
                warnings.append(f"check numbers not in resume {sorted(new)}: {questions[i]}")
            answers[i] = text
    for w in warnings:
        log.warning(w)
    return [ScreeningAnswer(question=q, answer=answers[i]) for i, q in enumerate(questions)], \
        warnings


# ---- packet ----------------------------------------------------------------


def _ascii_tokens(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.findall(r"[A-Za-z0-9]+", plain)


def pdf_names(full_name: str, company: str | None) -> dict[str, str]:
    """``{'resume.pdf': 'First_Last_Resume_Company.pdf', 'cover_letter.pdf': ...}``."""
    tokens = _ascii_tokens(full_name)
    person = "_".join([tokens[0], tokens[-1]] if len(tokens) > 1 else tokens) or "Resume"
    org = "".join(_ascii_tokens(company or ""))
    suffix = f"_{org}" if org else ""
    return {"resume.pdf": f"{person}_Resume{suffix}.pdf",
            "cover_letter.pdf": f"{person}_CoverLetter{suffix}.pdf"}


def why_company(letter: CoverLetter | None, sentences: int = WHY_SENTENCES) -> str | None:
    """The first few sentences of the cover letter's first body paragraph."""
    if letter is None or not letter.body:
        return None
    parts = re.split(r"(?<=[.!?])\s+", letter.body[0].strip())
    return " ".join(parts[:sentences]) or None


def _job_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise KeyError(f"no job for slug {slug!r}")
    return row[0]


def _copy_pdfs(out_dir: Path, master: MasterResume | None, company: str | None,
               warnings: list[str]) -> tuple[list[str], list[str]]:
    """Copy compiled PDFs to their upload names; return (files, missing source names)."""
    files: list[str] = []
    missing: list[str] = []
    names = pdf_names(master.name, company) if master else {}
    for src_name in ("resume.pdf", "cover_letter.pdf"):
        src = out_dir / src_name
        if not src.is_file():
            missing.append(src_name)
            continue
        if not names:
            warnings.append(f"no master resume name; {src_name} not renamed")
            files.append(str(src))
            continue
        target = out_dir / names[src_name]
        shutil.copy2(src, target)
        files.append(str(target))
    return files, missing


def build_packet(conn: sqlite3.Connection, cfg: Config, slug: str, llm: LLM | None = None,
                 questions: list[str] | None = None,
                 master_path: str | Path | None = None,
                 profile_path: str | Path | None = None) -> Path:
    """Write runs/<slug>/packet.md, copy renamed PDFs, save a 'packet' artifact; return the path."""
    job = inputs.get_job(conn, slug)
    job_id = _job_id(conn, slug)
    out_dir = cfg.paths.runs / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    gaps = db.latest_artifact(conn, job_id, "gaps", GapReport)
    tailored = db.latest_artifact(conn, job_id, "resume", TailoredResume)
    letter = db.latest_artifact(conn, job_id, "cover_letter", CoverLetter)
    try:
        master: MasterResume | None = inputs.load_master(
            master_path or cfg.root / "data" / "master_resume.yaml")
    except (OSError, ValidationError) as err:
        master = None
        warnings.append(f"master resume not loaded: {str(err)[:200]}")
    profile = load_profile(profile_path or cfg.root / "data" / "profile.yaml")

    ats = detect_ats(job.url)
    channel, reason = recommend_channel(job, ats)
    files, missing_pdfs = _copy_pdfs(out_dir, master, job.company, warnings)

    tex_path = out_dir / "resume.tex"
    cov = Coverage()
    if not tex_path.is_file():
        warnings.append(f"{tex_path.name} not found; run 'cieea docs {slug}' first")
    elif gaps is None:
        warnings.append(f"no gaps artifact; run 'cieea gaps {slug}' for keywords_to_surface")
    else:
        cov = keyword_coverage(tex_path.read_text(encoding="utf-8"), gaps.keywords_to_surface)

    screening: list[ScreeningAnswer] = []
    if questions:
        if tailored is None:
            warnings.append("no tailored resume artifact; answers use no resume facts")
        screening, w = screening_answers(llm, questions, tailored, profile, master)
        warnings += w

    packet = Packet(ats=ats, channel=channel, channel_reason=reason, keywords_found=cov.found,
                    keywords_missing=cov.missing, files=files, screening=screening,
                    warnings=warnings)
    db.save_artifact(conn, job_id, "packet", packet)
    links = profile.links or (master.links if master else {})
    md = render_packet_md(job, slug, packet, profile, why_company(letter), links, missing_pdfs)
    path = out_dir / "packet.md"
    path.write_text(md, encoding="utf-8")
    log.info("Wrote packet for %s -> %s", slug, path)
    return path


def _left(value: str | None) -> str:
    return value if value else "_left for you_"


def render_packet_md(job: JobPosting, slug: str, packet: Packet, profile: Profile,
                     why: str | None, links: dict[str, str], missing_pdfs: list[str]) -> str:
    """The six packet sections: channel, files, keywords, fields, answers, checklist."""
    title = f"# Application packet: {job.title}" + (f" - {job.company}" if job.company else "")
    lines = [title, "", "## 1. Recommended channel", "",
             f"- **Channel:** {packet.channel}",
             f"- **ATS:** {ATS_LABELS.get(packet.ats or '', 'none detected')}",
             f"- **Why:** {packet.channel_reason}"]
    if job.url:
        lines.append(f"- **Posting:** {job.url} (open with `cieea open {slug}`)")
    lines += ["", "## 2. Files", ""]
    lines += [f"- `{f}`" for f in packet.files] or ["_no PDFs found_"]
    if missing_pdfs:
        lines += ["", f"Missing: {', '.join(missing_pdfs)}. Compile with `cieea docs {slug} "
                  "--compile`, or export the PDFs from Overleaf (`--zip`), save them in "
                  f"runs/{slug}/ and re-run `cieea packet {slug}`."]
    lines += ["", "## 3. Keyword check", ""]
    total = len(packet.keywords_found) + len(packet.keywords_missing)
    if total:
        lines.append(f"{len(packet.keywords_found)}/{total} keywords appear in the resume.")
        lines.append(f"- **Found:** {', '.join(packet.keywords_found) or '-'}")
        lines.append(f"- **Missing:** {', '.join(packet.keywords_missing) or '-'}")
    else:
        lines.append("_not checked (see warnings)_")
    sponsorship = profile_value(profile, "needs_sponsorship")
    lines += ["", "## 4. Ready-to-paste fields", "",
              f"- **Work authorization:** {_left(profile.work_authorization)}",
              f"- **Needs sponsorship:** {_left(sponsorship)}",
              f"- **Earliest start:** {_left(profile.earliest_start)}",
              f"- **Relocation:** {_left(profile.relocation)}",
              f"- **Salary expectation:** {_left(profile.salary_expectation)}",
              "", "**Why this company:**", "", why or "_left for you (no cover letter yet)_",
              "", "**Links:**", ""]
    lines += [f"- {k}: {v}" for k, v in links.items()] or ["_left for you_"]
    lines += ["", "## 5. Screening answers", ""]
    if packet.screening:
        for a in packet.screening:
            lines += [f"**Q: {a.question}**", "", a.answer, ""]
        lines.append("_Drafts: review every answer before pasting._")
    else:
        lines.append(f"_none requested (use `cieea packet {slug} --questions q.txt`)_")
    lines += ["", "## 6. Checklist", ""]
    lines += [f"- [ ] {item}" for item in CHECKLIST]
    if packet.warnings:
        lines += ["", "## Warnings", ""]
        lines += [f"- {w}" for w in packet.warnings]
    return "\n".join(lines).rstrip() + "\n"


# ---- tracker ---------------------------------------------------------------


@dataclass
class Application:
    """One tracked application joined with its job."""

    id: int
    slug: str
    title: str | None
    company: str | None
    channel: str
    applied_on: str
    status: str
    follow_up_on: str | None
    resume_version: int | None
    notes: str | None


_SELECT = """SELECT a.id, j.slug, j.title, j.company, a.channel, a.applied_on, a.status,
                    a.follow_up_on, a.resume_version, a.notes
             FROM applications a JOIN jobs j ON j.id = a.job_id"""


def _rows(conn: sqlite3.Connection, where: str = "", params: tuple = ()) -> list[Application]:
    sql = f"{_SELECT} {where} ORDER BY a.applied_on, a.id"
    return [Application(*tuple(r)) for r in conn.execute(sql, params).fetchall()]


def record_application(conn: sqlite3.Connection, slug: str, channel: str,
                       applied_on: dt.date | None = None, today: dt.date | None = None,
                       notes: str | None = None) -> Application:
    """Record that you applied (by hand); follow-up defaults to applied date + 7 days."""
    if channel not in CHANNELS:
        raise ValueError(f"channel must be one of {', '.join(CHANNELS)}")
    job_id = _job_id(conn, slug)
    applied = applied_on or today or dt.date.today()
    follow = applied + dt.timedelta(days=FOLLOW_UP_DAYS)
    version = conn.execute("SELECT MAX(version) FROM artifacts WHERE job_id = ? AND kind = ?",
                           (job_id, "resume")).fetchone()[0]
    with conn:
        cur = conn.execute(
            """INSERT INTO applications (job_id, channel, applied_on, follow_up_on,
               resume_version, notes) VALUES (?, ?, ?, ?, ?, ?)""",
            (job_id, channel, applied.isoformat(), follow.isoformat(), version, notes))
        conn.execute("UPDATE jobs SET status = 'applied' WHERE id = ?", (job_id,))
    return _rows(conn, "WHERE a.id = ?", (cur.lastrowid,))[0]


def list_applications(conn: sqlite3.Connection, status: str | None = None) -> list[Application]:
    """All applications, optionally only those with ``status``."""
    return _rows(conn, "WHERE a.status = ?", (status,)) if status else _rows(conn)


def due_followups(conn: sqlite3.Connection, today: dt.date | None = None) -> list[Application]:
    """Applications still 'applied' whose follow-up date is today or earlier."""
    day = (today or dt.date.today()).isoformat()
    return _rows(conn, "WHERE a.status = 'applied' AND a.follow_up_on <= ?", (day,))
