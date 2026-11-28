"""Phase 6: ranked networking targets, search links and draft connection notes.

Nothing here fetches LinkedIn: search URLs are only built for you to click.
The only HTTP is GitHub's public ``/users/{login}`` through the cached Fetcher,
and nothing is ever sent; notes are drafts you paste yourself.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import quote, quote_plus

from pydantic import ValidationError

from cieea import db, inputs
from cieea.apply import load_profile
from cieea.config import Config
from cieea.llm import LLM
from cieea.prompts import NOTES
from cieea.research import github
from cieea.research.http import Fetcher
from cieea.schemas import (
    ConnectionNotes, ContactList, ContactTarget, JobPosting, RepoEvidence, ResearchReport,
    TailoredResume,
)

log = logging.getLogger(__name__)

LINKEDIN_PEOPLE = "https://www.linkedin.com/search/results/people/?keywords="
GOOGLE_SEARCH = "https://www.google.com/search?q="
MAX_NOTE_CHARS = 280
MAX_MAINTAINERS = 10
FOLLOW_UP_DAYS = 5
HIGHLIGHT_BULLETS = 3
STATUSES = ("to_contact", "requested", "connected", "replied", "referred")
MAINTAINER = "repo maintainer"
COMMUNITY = "community maintainer"

# ---- search links ----------------------------------------------------------


def _words(words: str | Iterable[str]) -> str:
    parts = [words] if isinstance(words, str) else list(words)
    return " ".join(" ".join(p.split()) for p in parts if p and p.strip())


def linkedin_people_url(words: str | Iterable[str]) -> str:
    """A LinkedIn people-search URL for ``words`` (built for you to click; never fetched)."""
    return LINKEDIN_PEOPLE + quote(_words(words), safe="")


def xray_url(company: str, words: str | Iterable[str]) -> str:
    """A Google search for public LinkedIn profiles: site:linkedin.com/in "Company" "words"."""
    query = f'site:linkedin.com/in "{_words(company)}"'
    role = _words(words)
    if role:
        query += f' "{role}"'
    return GOOGLE_SEARCH + quote_plus(query)


# ---- company matching ------------------------------------------------------

_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co",
             "company", "gmbh", "plc", "sa", "ag", "bv"}


def normalize_company(name: str | None) -> str:
    """Lowercase, drop '@', punctuation and legal suffixes (Inc, LLC, ...)."""
    tokens = re.findall(r"[a-z0-9]+", (name or "").lower().replace("@", " "))
    while len(tokens) > 1 and tokens[-1] in _SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def company_matches(profile_company: str | None, company: str,
                    aliases: Iterable[str] = ()) -> bool:
    """True if a GitHub profile ``company`` field names ``company`` (or one of ``aliases``).

    The field may list several orgs (``"@acme, @other"``); any one matching counts.
    """
    if not profile_company:
        return False
    wanted = {normalize_company(n) for n in (company, *aliases)} - {""}
    parts = [profile_company, *re.split(r"[,;/|]|\s(?=@)", profile_company)]
    return any(normalize_company(p) in wanted for p in parts)


# ---- targets ---------------------------------------------------------------


def _target(category: str, who: str, why: str, company: str, words: list[str],
            github_url: str | None = None) -> ContactTarget:
    return ContactTarget(category=category, who=who, why=why,
                         find_url=linkedin_people_url([*words, company]),
                         alt_url=xray_url(company, words), github_url=github_url)


def _contributors(repos: list[RepoEvidence]) -> list[tuple[str, int, list[str]]]:
    """(login, total contributions, repos) ordered by contributions, bots dropped."""
    seen: dict[str, tuple[int, list[str]]] = {}
    for repo in repos:
        for c in repo.contributors:
            if c.login.endswith("[bot]"):
                continue
            total, names = seen.get(c.login, (0, []))
            seen[c.login] = (total + c.contributions, [*names, repo.full_name])
    ranked = sorted(seen.items(), key=lambda kv: (-kv[1][0], kv[0].lower()))
    return [(login, total, names) for login, (total, names) in ranked]


def maintainer_targets(fetcher: Fetcher, repos: list[RepoEvidence], company: str,
                       orgs: Iterable[str] = ()) -> list[ContactTarget]:
    """Top contributors of the scanned repos, split by whether their GitHub company matches.

    Uses only public profile fields (login, name, company, html_url); never emails.
    Employees come first, then community maintainers.
    """
    employees: list[ContactTarget] = []
    community: list[ContactTarget] = []
    for login, total, names in _contributors(repos)[:MAX_MAINTAINERS]:
        user = fetcher.get_json(f"{github.API}/users/{quote(login)}")
        if not isinstance(user, dict):
            continue
        name = user.get("name") or login
        profile = user.get("html_url") or f"https://github.com/{login}"
        repo_list = ", ".join(names[:3])
        if company_matches(user.get("company"), company, orgs):
            employees.append(_target(
                MAINTAINER, f"{name} (@{login})",
                f"top contributor to {repo_list} ({total} commits); GitHub lists {company}",
                company, [name], github_url=profile))
        else:
            community.append(ContactTarget(
                category=COMMUNITY, who=f"{name} (@{login})",
                why=f"contributes to {repo_list} ({total} commits); not listed as {company} staff",
                find_url=profile, github_url=profile))
    return employees + community


_SENIORITY = {"senior", "sr", "junior", "jr", "staff", "principal", "lead", "intern", "entry",
              "level", "mid", "i", "ii", "iii", "iv", "engineer", "developer", "software",
              "engineering", "remote", "hybrid"}


def team_words(title: str) -> str:
    """The team part of a job title: 'Senior Backend Engineer (Remote)' -> 'Backend'."""
    words = re.findall(r"[A-Za-z0-9+#.]+", re.sub(r"\(.*?\)", " ", title))
    kept = [w for w in words if w.lower().strip(".") not in _SENIORITY]
    return " ".join(kept)


def build_targets(job: JobPosting, research: ResearchReport | None, cfg: Config,
                  maintainers: Iterable[ContactTarget] = ()) -> list[ContactTarget]:
    """All targets in the guide's priority order (maintainers first)."""
    company = job.company or (research.company.name if research else "")
    if not company:
        return list(maintainers)
    team = team_words(job.title)
    techs = job.tech_stack[:2]
    targets = list(maintainers)
    targets.append(_target("team engineer", f"{job.title} on the {company} team",
                           f"same role{' and stack (' + ', '.join(techs) + ')' if techs else ''}",
                           company, [job.title, *techs]))
    lead = f"engineering manager {team}".strip()
    targets.append(_target("hiring manager", f"Engineering manager / head of {team or 'engineering'}",
                           f"likely manages the {job.title} hire", company, [lead]))
    school = cfg.networking.school
    if school:
        targets.append(_target("alumni", f"{school} alumni at {company}",
                               f"shared school ({school})", company, [school]))
    targets.append(_target("recruiter", f"Technical recruiter / talent acquisition at {company}",
                           "handles engineering hiring", company, ["technical recruiter"]))
    targets.append(_target("engineering leader",
                           f"VP Engineering / CTO / Director of Engineering at {company}",
                           "sets engineering direction", company, ["VP Engineering"]))
    return targets


# ---- notes -----------------------------------------------------------------


def trim_note(text: str, limit: int = MAX_NOTE_CHARS) -> str:
    """Return ``text`` within ``limit`` chars, cut at a sentence boundary (else a word)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[:limit + 1]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", head) if m.end() <= limit]
    if ends:
        return head[:ends[-1]].strip()
    cut = head[:limit].rsplit(" ", 1)[0].rstrip(",;:- ")
    return cut[:limit]


def highlights(tailored: TailoredResume | None) -> list[str]:
    """True candidate facts for the notes: tailored summary plus the first bullets."""
    if tailored is None:
        return []
    bullets = [b.text for e in [*tailored.experience, *tailored.projects] for b in e.bullets]
    return [s for s in [tailored.summary, *bullets[:HIGHLIGHT_BULLETS]] if s]


def draft_notes(llm: LLM | None, job: JobPosting, tailored: TailoredResume | None,
                targets: list[ContactTarget]) -> tuple[list[ContactTarget], list[str]]:
    """Fill ``note_draft`` for every target with one 'write' call; notes are <= 280 chars.

    With ``llm=None`` no call is made and notes stay empty.
    """
    warnings: list[str] = []
    if not targets:
        return targets, warnings
    if llm is None:
        return targets, ["--no-llm: connection notes left for you"]
    prompt = NOTES.format(
        title=job.title, company=job.company or "the company",
        highlights=json.dumps(highlights(tailored), ensure_ascii=False),
        targets="\n".join(f"{i + 1}. {t.category} | {t.who} | {t.why}"
                          for i, t in enumerate(targets)),
    )
    notes = llm.structured("write", prompt, ConnectionNotes).notes
    if len(notes) != len(targets):
        warnings.append(f"expected {len(targets)} notes, got {len(notes)}")
    out: list[ContactTarget] = []
    for i, target in enumerate(targets):
        note = notes[i].strip() if i < len(notes) and notes[i].strip() else None
        if note and len(" ".join(note.split())) > MAX_NOTE_CHARS:
            warnings.append(f"note {i + 1} trimmed to {MAX_NOTE_CHARS} characters")
        out.append(target.model_copy(update={"note_draft": trim_note(note) if note else None}))
    for w in warnings:
        log.warning(w)
    return out, warnings


# ---- templates and markdown ------------------------------------------------


def thank_you_template(job: JobPosting) -> str:
    """Message to send after someone accepts your connection request."""
    return (f"Thanks for connecting, [Name]. I'm applying for the {job.title} role at "
            f"{job.company or '[Company]'} and would value 15 minutes of your perspective on "
            "the team and how it works. Would [day/time] suit you?")


def referral_template(job: JobPosting, resume_link: str | None, fit: str | None) -> str:
    """Referral ask to send only after a conversation."""
    return "\n".join([
        f"Hi [Name], thanks again for the chat about {job.company or '[Company]'}.",
        f"I've decided to apply for the {job.title} role: {job.url or '[job link]'}",
        f"Resume: {resume_link or '[resume link]'}",
        f"Why I fit: {fit or '[2-line fit summary]'}",
        "If you're comfortable referring me, I'd be grateful; no worries if not.",
    ])


def _cell(text: str | None) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


@dataclass
class Contact:
    """One saved contact row."""

    id: int
    job_id: int
    category: str
    who: str
    why: str
    find_url: str
    note_draft: str | None
    status: str
    next_action_on: str | None
    notes: str | None


def render_contacts_md(job: JobPosting, contacts: list[Contact], targets: list[ContactTarget],
                       resume_link: str | None, fit: str | None,
                       warnings: list[str]) -> str:
    """contacts.md: ranked table, draft notes, thank-you and referral templates."""
    by_find = {t.find_url: t for t in targets}
    lines = [f"# Contacts: {job.title}" + (f" - {job.company}" if job.company else ""), "",
             "Ranked by priority. Free LinkedIn accounts limit personalised invitations: "
             "send the top 5-10 first. Nothing is sent for you.", "",
             "| id | category | who | why | status | links |",
             "| --- | --- | --- | --- | --- | --- |"]
    for c in contacts:
        t = by_find.get(c.find_url)
        links = [f"[find]({c.find_url})"]
        if t and t.alt_url:
            links.append(f"[web search]({t.alt_url})")
        if t and t.github_url and t.github_url != c.find_url:
            links.append(f"[GitHub]({t.github_url})")
        lines.append(f"| {c.id} | {c.category} | {_cell(c.who)} | {_cell(c.why)} | {c.status} | "
                     f"{' '.join(links)} |")
    if not contacts:
        lines.append("| - | - | _no targets (job has no company)_ | | | |")
    lines += ["", "## Draft connection notes", ""]
    for c in contacts:
        lines.append(f"**{c.id}. {c.who}** ({c.category})")
        lines.append("")
        if c.note_draft:
            lines += [f"> {c.note_draft}", "", f"_{len(c.note_draft)}/{MAX_NOTE_CHARS} characters_"]
        else:
            lines.append("_note left for you_")
        lines.append("")
    lines += ["After sending: `cieea contacted <id> --status requested` "
              f"(follow up in {FOLLOW_UP_DAYS} days; see `cieea outreach`).", "",
              "## Thank-you after connecting", "", "```text", thank_you_template(job), "```", "",
              "## Referral ask (only after a conversation)", "", "```text",
              referral_template(job, resume_link, fit), "```"]
    if warnings:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in warnings]
    return "\n".join(lines).rstrip() + "\n"


# ---- storage and follow-up -------------------------------------------------

_SELECT = """SELECT id, job_id, category, who, why, find_url, note_draft, status,
                    next_action_on, notes FROM contacts"""


def _rows(conn: sqlite3.Connection, where: str = "", params: tuple = ()) -> list[Contact]:
    return [Contact(*tuple(r)) for r in conn.execute(f"{_SELECT} {where} ORDER BY id", params)]


def list_contacts(conn: sqlite3.Connection, job_id: int) -> list[Contact]:
    """Every contact for a job, in rank order."""
    return _rows(conn, "WHERE job_id = ?", (job_id,))


def save_contacts(conn: sqlite3.Connection, job_id: int,
                  targets: list[ContactTarget]) -> list[Contact]:
    """Replace the job's untouched ('to_contact') rows; keep rows you have progressed.

    A target whose find_url matches a progressed row is not re-added.
    """
    with conn:
        conn.execute("DELETE FROM contacts WHERE job_id = ? AND status = 'to_contact'", (job_id,))
        kept = {r[0] for r in conn.execute("SELECT find_url FROM contacts WHERE job_id = ?",
                                           (job_id,))}
        for t in targets:
            if t.find_url in kept:
                continue
            conn.execute(
                """INSERT INTO contacts (job_id, category, who, why, find_url, note_draft)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (job_id, t.category, t.who, t.why, t.find_url, t.note_draft))
    return list_contacts(conn, job_id)


def update_contact(conn: sqlite3.Connection, contact_id: int, status: str,
                   today: dt.date | None = None) -> Contact:
    """Set a contact's status; 'requested' schedules a follow-up in 5 days."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if not _rows(conn, "WHERE id = ?", (contact_id,)):
        raise KeyError(f"no contact with id {contact_id}")
    day = today or dt.date.today()
    with conn:
        if status == "requested":
            conn.execute("UPDATE contacts SET status = ?, next_action_on = ? WHERE id = ?",
                         (status, (day + dt.timedelta(days=FOLLOW_UP_DAYS)).isoformat(),
                          contact_id))
        elif status == "referred":
            conn.execute("UPDATE contacts SET status = ?, next_action_on = NULL WHERE id = ?",
                         (status, contact_id))
        else:
            conn.execute("UPDATE contacts SET status = ? WHERE id = ?", (status, contact_id))
    return _rows(conn, "WHERE id = ?", (contact_id,))[0]


def due_outreach(conn: sqlite3.Connection, today: dt.date | None = None) -> list[Contact]:
    """Contacts whose next action is today or earlier and that are not yet 'referred'."""
    day = (today or dt.date.today()).isoformat()
    return _rows(conn, "WHERE next_action_on IS NOT NULL AND next_action_on <= ? "
                       "AND status != 'referred'", (day,))


# ---- orchestration ---------------------------------------------------------


def _job_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise KeyError(f"no job for slug {slug!r}")
    return row[0]


def _resume_link(cfg: Config, warnings: list[str]) -> str | None:
    links = dict(load_profile(cfg.root / "data" / "profile.yaml").links)
    if not links:
        try:
            links = inputs.load_master(cfg.root / "data" / "master_resume.yaml").links
        except (OSError, ValidationError):
            links = {}
    for key in ("Resume", "Portfolio", "LinkedIn", "GitHub"):
        if links.get(key):
            return links[key]
    warnings.append("no resume/portfolio link in data/profile.yaml; referral template has a gap")
    return None


def run_contacts(conn: sqlite3.Connection, cfg: Config, llm: LLM | None, fetcher: Fetcher | None,
                 slug: str) -> Path:
    """Build targets, draft notes, save contacts and write runs/<slug>/contacts.md."""
    job = inputs.get_job(conn, slug)
    job_id = _job_id(conn, slug)
    warnings: list[str] = []
    research = db.latest_artifact(conn, job_id, "research", ResearchReport)
    tailored = db.latest_artifact(conn, job_id, "resume", TailoredResume)
    company = job.company or (research.company.name if research else "")
    maintainers: list[ContactTarget] = []
    if research is None:
        warnings.append(f"no research artifact; run 'cieea research {slug}' for repo maintainers")
    elif fetcher is not None and company:
        maintainers = maintainer_targets(fetcher, research.repos, company,
                                         research.company.github_orgs)
    if tailored is None:
        warnings.append(f"no tailored resume; run 'cieea docs {slug}' for note highlights")
    if not cfg.networking.school:
        warnings.append("networking.school not set in config.yaml; alumni search skipped")
    targets = build_targets(job, research, cfg, maintainers)
    targets, w = draft_notes(llm, job, tailored, targets)
    warnings += w
    resume_link = _resume_link(cfg, warnings)
    db.save_artifact(conn, job_id, "contacts", ContactList(targets=targets, warnings=warnings))
    contacts = save_contacts(conn, job_id, targets)
    out = cfg.paths.runs / slug / "contacts.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    fit = tailored.summary if tailored and tailored.summary else None
    out.write_text(render_contacts_md(job, contacts, targets, resume_link, fit,
                                      warnings), encoding="utf-8")
    log.info("Wrote %d contacts for %s -> %s", len(contacts), slug, out)
    return out

