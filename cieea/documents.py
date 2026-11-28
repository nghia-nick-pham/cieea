"""Phase 4: tailored LaTeX resume and cover letter.

Two ``write`` calls (each repaired at most once) produce the content; Python
validates every line against the master resume (the anti-fabrication gate),
falls back to master text where needed, and Jinja2 renders ``.tex`` files.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

import jinja2

from cieea import db, inputs
from cieea.analysis import resume_terms, term_key
from cieea.config import Config
from cieea.llm import LLM, LLMError
from cieea.prompts import COVER, REPAIR, TAILOR
from cieea.research import techdetect
from cieea.schemas import (
    Bullet, CoverLetter, GapReport, JobPosting, MasterResume, ResearchReport, ResumeEntry,
    TailoredBullet, TailoredEntry, TailoredResume,
)

log = logging.getLogger(__name__)

MAX_BULLET_CHARS = 220
MAX_BULLETS_PER_ROLE = 5
MAX_BULLETS_TOTAL = 16
MIN_LETTER_WORDS = 250
MAX_LETTER_WORDS = 380
MAX_RESPONSIBILITIES = 8
MAX_FACTS = 20
FACT_CAP = 300
TOP_REPOS = 5
COMPILE_TIMEOUT_S = 180
TEX_FILES = ("resume.tex", "cover_letter.tex")

PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+/?")
_ANY_PR_URL = re.compile(r"https?://github\.com/[\w.-]+/[\w.-]+/pull/\d+/?", re.IGNORECASE)
_CONTRIB_WORDS = re.compile(r"\b(pull requests?|contributed to|my (?:pr|contribution)s?)\b",
                            re.IGNORECASE)
# Numbers as in the guide; a k/m suffix only counts when it is not the start of a word (ms, km).
_NUM = re.compile(r"\d+(?:\.\d+)?(?:[%+]|[kKmM](?![A-Za-z]))?")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_URL = re.compile(r"https?://\S+")
_SIGNAL_URL = re.compile(r"\[(https?://[^\]\s]+)\]\s*$")

Section = Literal["experience", "projects"]
SECTIONS: tuple[Section, ...] = ("experience", "projects")


# ---- LaTeX escaping and Jinja2 ---------------------------------------------


class Tex(str):
    """A string that is already valid LaTeX; ``tex_escape`` leaves it unchanged."""


_TEX_MAP = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
    "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
}
_TEX_RE = re.compile("|".join(re.escape(k) for k in _TEX_MAP))


def tex_escape(value: Any) -> str:
    """Escape ``& % $ # _ { } ~ ^ \\`` in ``value`` for LaTeX; None renders as ''."""
    if value is None or isinstance(value, jinja2.Undefined):
        return ""
    if isinstance(value, Tex):
        return value
    return _TEX_RE.sub(lambda m: _TEX_MAP[m.group(0)], str(value))


def safe_url(value: Any) -> Tex:
    """Prepare a URL for ``\\href``: escape only ``%`` and ``#``."""
    return Tex(str(value or "").replace("%", r"\%").replace("#", r"\#"))


def make_env() -> jinja2.Environment:
    """Jinja2 environment for LaTeX templates: ((* *)) blocks, ((( ))) values, ((= =)) comments."""
    env = jinja2.Environment(
        loader=jinja2.PackageLoader("cieea", "templates"),
        block_start_string="((*", block_end_string="*))",
        variable_start_string="(((", variable_end_string=")))",
        comment_start_string="((=", comment_end_string="=))",
        trim_blocks=True, lstrip_blocks=True, autoescape=False,
        keep_trailing_newline=True, undefined=jinja2.StrictUndefined,
        finalize=tex_escape,
    )
    env.filters["safe_url"] = safe_url
    return env


# ---- small text helpers ----------------------------------------------------


def numbers(text: str) -> set[str]:
    """Number tokens (``\\d+(\\.\\d+)?`` with %, +, k or M suffix), lowercased, commas removed."""
    return {m.lower() for m in _NUM.findall(_THOUSANDS.sub("", text or ""))}


def techs(text: str) -> set[str]:
    """Term keys of the technologies ``techdetect`` finds in ``text``."""
    return {term_key(t) for t in techdetect.detect(text or "")}


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _dates(entry: ResumeEntry) -> str:
    def fmt(v: str | None) -> str:
        return "Present" if (v or "").lower() == "present" else (v or "")
    start, end = fmt(entry.start), fmt(entry.end)
    return f"{start} -- {end}" if start and end else start or end


def _section_entries(master: MasterResume, section: str) -> dict[str, ResumeEntry]:
    return {e.id: e for e in getattr(master, section)}


def _master_text(master: MasterResume) -> str:
    parts = [master.summary or ""]
    for e in master.entries():
        parts += [e.title or "", e.org or "", *(b.text for b in e.bullets)]
    parts += master.certifications
    return "\n".join(parts)


# ---- tailoring prompt ------------------------------------------------------


def condense_job(job: JobPosting) -> dict[str, Any]:
    """The job fields the writing prompts need, nothing more."""
    return {
        "title": job.title, "company": job.company, "seniority": job.seniority,
        "summary": job.summary,
        "responsibilities": job.responsibilities[:MAX_RESPONSIBILITIES],
        "requirements": [{"text": r.text, "must": r.must_have} for r in job.requirements],
        "tech_stack": job.tech_stack,
    }


def _entry_header(entry: ResumeEntry) -> str:
    details = ", ".join(x for x in (entry.title, entry.org, _dates(entry).replace(" -- ", " - "))
                        if x)
    return f"{entry.id} ({details})" if details else entry.id


def master_bullet_lines(master: MasterResume) -> str:
    """Every master bullet as ``id: text [skills]``, grouped under entry headers."""
    lines: list[str] = []
    for title, entries in (("EXPERIENCE", master.experience), ("PROJECTS", master.projects)):
        if not entries:
            continue
        lines.append(title)
        for e in entries:
            lines.append(_entry_header(e))
            lines += [f"  {b.id}: {b.text} [{', '.join(b.skills)}]" for b in e.bullets]
    if master.education:
        lines.append("EDUCATION (ids for include_education_ids)")
        lines += [_entry_header(e) for e in master.education]
    lines.append("MASTER SKILLS: " + _dumps(master.skills))
    return "\n".join(lines)


def build_tailor_prompt(job: JobPosting, gaps: GapReport | None, master: MasterResume) -> str:
    """Fill TAILOR with the condensed job, keywords, reword items and all master bullets."""
    keywords = gaps.keywords_to_surface if gaps else []
    reword = [{"requirement": i.requirement, "detail": i.detail, "bullet_ids": i.resume_evidence}
              for i in (gaps.items if gaps else []) if i.action == "reword"]
    return TAILOR.format(
        title=job.title, company=job.company or "the company",
        keywords=_dumps(keywords), reword_items=_dumps(reword),
        job=_dumps(condense_job(job)), bullets=master_bullet_lines(master),
    )


def tailor(llm: LLM, job: JobPosting, gaps: GapReport | None,
           master: MasterResume) -> TailoredResume:
    """One ``write`` call returning a (not yet validated) TailoredResume."""
    return llm.structured("write", build_tailor_prompt(job, gaps, master), TailoredResume)


# ---- validation (the anti-fabrication gate) --------------------------------


@dataclass
class Violation:
    """One broken rule in a tailored resume."""

    rule: Literal["source", "numbers", "tech", "skills", "length", "summary"]
    where: str
    detail: str

    def __str__(self) -> str:
        return f"[{self.rule}] {self.where}: {self.detail}"


def bullet_problems(text: str, source: Bullet) -> list[tuple[str, str]]:
    """(rule, detail) for each way ``text`` claims more than ``source`` supports."""
    out: list[tuple[str, str]] = []
    new_nums = numbers(text) - numbers(source.text)
    if new_nums:
        out.append(("numbers", f"numbers not in source bullet: {sorted(new_nums)}"))
    allowed = techs(source.text) | {term_key(s) for s in source.skills}
    new_techs = techs(text) - allowed
    if new_techs:
        out.append(("tech", f"technologies not in source bullet: {sorted(new_techs)}"))
    if len(text) > MAX_BULLET_CHARS:
        out.append(("length", f"{len(text)} characters (max {MAX_BULLET_CHARS})"))
    return out


def summary_problems(summary: str, master: MasterResume) -> list[str]:
    """Numbers and technologies in the summary that the master resume never mentions."""
    out: list[str] = []
    new_nums = numbers(summary) - numbers(_master_text(master))
    if new_nums:
        out.append(f"numbers not in master resume: {sorted(new_nums)}")
    new_techs = techs(summary) - resume_terms(master)
    if new_techs:
        out.append(f"technologies not in master resume: {sorted(new_techs)}")
    return out


def _allowed_skills(master: MasterResume) -> set[str]:
    return {term_key(s) for s in master.all_skills()}


def validate_tailored(t: TailoredResume, master: MasterResume) -> list[Violation]:
    """Check sources, numbers, technologies, skills, length and summary facts."""
    out: list[Violation] = []
    bullets = master.all_bullets()
    seen: set[str] = set()
    total = 0
    for section in SECTIONS:
        known = _section_entries(master, section)
        for entry in getattr(t, section):
            master_entry = known.get(entry.source_id)
            if master_entry is None:
                out.append(Violation("source", f"{section} {entry.source_id}",
                                     "entry id not in master resume"))
                continue
            own = {b.id for b in master_entry.bullets}
            if len(entry.bullets) > MAX_BULLETS_PER_ROLE:
                out.append(Violation("length", entry.source_id,
                                     f"{len(entry.bullets)} bullets (max {MAX_BULLETS_PER_ROLE})"))
            total += len(entry.bullets)
            for b in entry.bullets:
                where = f"{entry.source_id}/{b.source_id}"
                if b.source_id not in bullets:
                    out.append(Violation("source", where, "bullet id not in master resume"))
                    continue
                if b.source_id not in own:
                    out.append(Violation("source", where, "bullet belongs to another entry"))
                    continue
                if b.source_id in seen:
                    out.append(Violation("source", where, "bullet id used twice"))
                    continue
                seen.add(b.source_id)
                out += [Violation(rule, where, detail)  # type: ignore[arg-type]
                        for rule, detail in bullet_problems(b.text, bullets[b.source_id])]
    if total > MAX_BULLETS_TOTAL:
        out.append(Violation("length", "resume", f"{total} bullets (max {MAX_BULLETS_TOTAL})"))

    allowed = _allowed_skills(master)
    for group, skills in t.skills.items():
        for skill in skills:
            if term_key(skill) not in allowed:
                out.append(Violation("skills", f"skills/{group}",
                                     f"{skill!r} is not in the master resume"))
    out += [Violation("summary", "summary", p) for p in summary_problems(t.summary, master)]
    edu = {e.id for e in master.education}
    out += [Violation("source", f"education {i}", "education id not in master resume")
            for i in t.include_education_ids if i not in edu]
    return out


def _master_order(entries: list[TailoredEntry], known: dict[str, ResumeEntry]) -> list[TailoredEntry]:
    order = {eid: n for n, eid in enumerate(known)}
    return sorted(entries, key=lambda e: order.get(e.source_id, len(order)))


def apply_fallback(t: TailoredResume, master: MasterResume
                   ) -> tuple[TailoredResume, list[str], dict[str, str]]:
    """Make ``t`` pass the gate: failing bullets revert to master text, unknown items are dropped.

    Returns the fixed resume (entries in master order), warnings, and
    ``{bullet_id: reason}`` for every bullet that fell back to master text.
    """
    warnings: list[str] = []
    fallback: dict[str, str] = {}
    seen: set[str] = set()
    fixed: dict[str, list[TailoredEntry]] = {}
    for section in SECTIONS:
        known = _section_entries(master, section)
        kept: list[TailoredEntry] = []
        for entry in getattr(t, section):
            master_entry = known.get(entry.source_id)
            if master_entry is None or entry.source_id in {e.source_id for e in kept}:
                warnings.append(f"dropped unknown or duplicate {section} entry {entry.source_id!r}")
                continue
            own = {b.id: b for b in master_entry.bullets}
            new: list[TailoredBullet] = []
            for b in entry.bullets:
                src = own.get(b.source_id)
                if src is None or b.source_id in seen:
                    warnings.append(f"dropped bullet {b.source_id!r} under {entry.source_id!r}: "
                                    "unknown, from another entry, or duplicate")
                    continue
                seen.add(b.source_id)
                problems = bullet_problems(b.text, src)
                if problems:
                    reason = "; ".join(d for _, d in problems)
                    fallback[src.id] = reason
                    warnings.append(f"{src.id} fell back to master text ({reason})")
                    b = TailoredBullet(source_id=src.id, text=src.text)
                new.append(b)
            if len(new) > MAX_BULLETS_PER_ROLE:
                warnings.append(f"trimmed {entry.source_id} to {MAX_BULLETS_PER_ROLE} bullets")
                new = new[:MAX_BULLETS_PER_ROLE]
            kept.append(TailoredEntry(source_id=entry.source_id, bullets=new))
        fixed[section] = _master_order(kept, known)

    budget = MAX_BULLETS_TOTAL
    for section in SECTIONS:
        for entry in fixed[section]:
            if len(entry.bullets) > budget:
                warnings.append(f"trimmed {entry.source_id} to {budget} bullets "
                                f"(max {MAX_BULLETS_TOTAL} overall)")
                entry.bullets = entry.bullets[:budget]
            budget -= len(entry.bullets)

    allowed = _allowed_skills(master)
    skills: dict[str, list[str]] = {}
    for group, values in t.skills.items():
        for s in values:
            if term_key(s) in allowed:
                skills.setdefault(group, []).append(s)
            else:
                warnings.append(f"dropped skill not in master resume: {s!r}")

    summary = t.summary
    problems = summary_problems(summary, master)
    if problems:
        warnings.append(f"summary fell back to master summary ({'; '.join(problems)})")
        summary = master.summary or ""

    edu_ids = {e.id for e in master.education}
    education = [i for i in dict.fromkeys(t.include_education_ids) if i in edu_ids]
    for bad in set(t.include_education_ids) - edu_ids:
        warnings.append(f"dropped unknown education id {bad!r}")

    for w in warnings:
        log.warning(w)
    return TailoredResume(summary=summary, skills=skills, experience=fixed["experience"],
                          projects=fixed["projects"], include_education_ids=education), \
        warnings, fallback


def repair(llm: LLM, prompt: str, previous: TailoredResume,
           violations: list[Violation]) -> TailoredResume:
    """One extra ``write`` call that lists the violations and asks for a fixed resume."""
    text = REPAIR.format(prompt=prompt, previous=previous.model_dump_json(),
                         violations="\n".join(f"- {v}" for v in violations))
    return llm.structured("write", text, TailoredResume)


@dataclass
class TailorOutcome:
    """A validated tailored resume plus what it took to get there."""

    resume: TailoredResume
    warnings: list[str] = field(default_factory=list)
    repaired: bool = False
    fallback: dict[str, str] = field(default_factory=dict)


def tailor_validated(llm: LLM, job: JobPosting, gaps: GapReport | None,
                     master: MasterResume) -> TailorOutcome:
    """Tailor, validate, repair once if needed, then fall back per bullet to master text."""
    prompt = build_tailor_prompt(job, gaps, master)
    t = llm.structured("write", prompt, TailoredResume)
    violations = validate_tailored(t, master)
    repaired = False
    if violations:
        log.warning("tailored resume has %d violation(s); asking for one repair", len(violations))
        try:
            t = repair(llm, prompt, t, violations)
            repaired = True
        except LLMError as err:
            log.warning("repair call failed, keeping first reply: %s", err)
    fixed, warnings, fallback = apply_fallback(t, master)
    return TailorOutcome(fixed, warnings, repaired, fallback)


# ---- cover letter ----------------------------------------------------------


def research_facts(research: ResearchReport | None) -> list[dict[str, str]]:
    """Company facts with the URL each came from (profile, signals, alignment, top repos)."""
    if research is None:
        return []
    c = research.company
    site = c.website or (c.sources[0] if c.sources else None)
    facts: list[dict[str, str]] = []

    def add(fact: str | None, url: str | None) -> None:
        if fact and url:
            facts.append({"fact": fact[:FACT_CAP], "url": url})

    add(c.about, site)
    for p in c.products:
        add(f"product: {p}", site)
    for s in c.engineering_signals:
        m = _SIGNAL_URL.search(s)
        add(_SIGNAL_URL.sub("", s).strip() if m else s, m.group(1) if m else site)
    for a in (research.alignment.job_alignment if research.alignment else []):
        add(f"{a.job_item}: {a.company_evidence}", a.evidence_url)
    for r in research.repos[:TOP_REPOS]:
        add(f"public repo {r.full_name}: {r.description or ''}".strip(), r.url)
    return facts[:MAX_FACTS]


def _norm_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


def allowed_urls(research: ResearchReport | None) -> set[str]:
    """URLs a cover letter fact may cite: company sources, repos, evidence and tech sources."""
    if research is None:
        return set()
    c = research.company
    urls = [*c.sources, c.website or "", *(r.url for r in research.repos)]
    urls += [a.evidence_url or "" for a in (research.alignment.job_alignment
                                            if research.alignment else [])]
    urls += [u for us in research.tech_sources.values() for u in us]
    urls += [f["url"] for f in research_facts(research)]
    return {_norm_url(u) for u in urls if u}


def resume_text(t: TailoredResume, master: MasterResume) -> str:
    """The tailored resume as plain text (for the cover letter prompt and number checks)."""
    lines = [t.summary] if t.summary else []
    if t.skills:
        lines.append("Skills: " + "; ".join(f"{g}: {', '.join(v)}" for g, v in t.skills.items()))
    for section in SECTIONS:
        known = _section_entries(master, section)
        for entry in getattr(t, section):
            e = known.get(entry.source_id)
            if e is not None:
                lines.append(_entry_header(e))
            lines += [f"- {b.text}" for b in entry.bullets]
    return "\n".join(lines)


def build_cover_prompt(job: JobPosting, research: ResearchReport | None, t: TailoredResume,
                       master: MasterResume, contribution: str | None = None) -> str:
    """Fill COVER with the condensed job, research facts and the tailored resume text."""
    facts = research_facts(research)
    return COVER.format(
        title=job.title, company=job.company or "the company",
        contribution=contribution or "none",
        job=_dumps(condense_job(job)),
        research=_dumps(facts) if facts else "(none)",
        resume=resume_text(t, master),
    )


def cover_letter(llm: LLM, job: JobPosting, research: ResearchReport | None,
                 tailored: TailoredResume, master: MasterResume,
                 contribution: str | None = None) -> CoverLetter:
    """One ``write`` call returning a (not yet validated) CoverLetter."""
    prompt = build_cover_prompt(job, research, tailored, master, contribution)
    return llm.structured("write", prompt, CoverLetter)


def validate_cover(letter: CoverLetter, research: ResearchReport | None,
                   tailored: TailoredResume, master: MasterResume,
                   contribution: str | None = None) -> list[str]:
    """Word count, cited URLs, numbers and contribution mentions; returns problems."""
    out: list[str] = []
    text = letter.text()
    words = len(text.split())
    if not MIN_LETTER_WORDS <= words <= MAX_LETTER_WORDS:
        out.append(f"{words} words (must be {MIN_LETTER_WORDS}-{MAX_LETTER_WORDS})")
    allowed = allowed_urls(research)
    for f in letter.facts_used:
        if _norm_url(f.source_url) not in allowed:
            out.append(f"facts_used source_url not in research: {f.source_url}")
    known = resume_text(tailored, master) + "\n" + \
        "\n".join(f["fact"] for f in research_facts(research))
    new_nums = numbers(_URL.sub(" ", text)) - numbers(known)
    if new_nums:
        out.append(f"numbers not in tailored resume or research: {sorted(new_nums)}")
    pr_urls = {_norm_url(u) for u in _ANY_PR_URL.findall(text)}
    if contribution is None:
        if pr_urls or _CONTRIB_WORDS.search(text):
            out.append("mentions a contribution but none was given with --contribution")
    elif pr_urls - {_norm_url(contribution)}:
        out.append(f"cites a PR other than {contribution}")
    return out


def letter_validated(llm: LLM, job: JobPosting, research: ResearchReport | None,
                     tailored: TailoredResume, master: MasterResume,
                     contribution: str | None = None) -> tuple[CoverLetter, list[str]]:
    """Write the letter, repair once if invalid, drop facts with unknown URLs; return warnings."""
    prompt = build_cover_prompt(job, research, tailored, master, contribution)
    letter = llm.structured("write", prompt, CoverLetter)
    problems = validate_cover(letter, research, tailored, master, contribution)
    if problems:
        log.warning("cover letter has %d problem(s); asking for one repair", len(problems))
        text = REPAIR.format(prompt=prompt, previous=letter.model_dump_json(),
                             violations="\n".join(f"- {p}" for p in problems))
        try:
            letter = llm.structured("write", text, CoverLetter)
        except LLMError as err:
            log.warning("repair call failed, keeping first letter: %s", err)
        problems = validate_cover(letter, research, tailored, master, contribution)
    allowed = allowed_urls(research)
    kept = [f for f in letter.facts_used if _norm_url(f.source_url) in allowed]
    if len(kept) != len(letter.facts_used):
        letter = letter.model_copy(update={"facts_used": kept})
    warnings = [f"cover letter: {p}" for p in problems]
    for w in warnings:
        log.warning(w)
    return letter, warnings


# ---- rendering -------------------------------------------------------------


def _header(master: MasterResume) -> dict[str, Any]:
    contacts: list[dict[str, str | None]] = []
    if master.location:
        contacts.append({"text": master.location, "url": None})
    if master.phone:
        contacts.append({"text": master.phone, "url": None})
    if master.email:
        contacts.append({"text": master.email, "url": f"mailto:{master.email}"})
    for label, url in master.links.items():
        shown = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
        contacts.append({"text": shown or label, "url": url})
    return {"name": master.name, "contacts": contacts}


def _entry_view(e: ResumeEntry, bullets: list[str]) -> dict[str, Any]:
    return {"title": e.title or "", "org": e.org or "", "location": e.location or "",
            "dates": _dates(e), "bullets": bullets}


def resume_context(master: MasterResume, t: TailoredResume) -> dict[str, Any]:
    """Plain-data view of the tailored resume for resume.tex.j2."""
    ctx: dict[str, Any] = {**_header(master), "summary": t.summary,
                           "skills": [{"group": g, "names": ", ".join(v)}
                                      for g, v in t.skills.items() if v]}
    for section in SECTIONS:
        known = _section_entries(master, section)
        ctx[section] = [_entry_view(known[e.source_id], [b.text for b in e.bullets])
                        for e in getattr(t, section) if e.source_id in known]
    edu_ids = t.include_education_ids or [e.id for e in master.education]
    edu = _section_entries(master, "education")
    ctx["education"] = [_entry_view(edu[i], [b.text for b in edu[i].bullets])
                        for i in edu if i in edu_ids]
    ctx["certifications"] = master.certifications
    return ctx


def letter_context(master: MasterResume, job: JobPosting, letter: CoverLetter) -> dict[str, Any]:
    """Plain-data view of the cover letter for cover_letter.tex.j2."""
    return {**_header(master), "company": job.company or "", "recipient": letter.recipient,
            "opening": letter.opening, "body": letter.body, "closing": letter.closing}


def _cell(value: str) -> str:
    return (value or "-").replace("|", "\\|").replace("\n", " ")


def render_changes_md(job: JobPosting, master: MasterResume, outcome: TailorOutcome,
                      letter: CoverLetter, letter_warnings: list[str]) -> str:
    """Master text beside tailored text for every change, plus warnings and cited facts."""
    t = outcome.resume
    lines = [f"# Resume changes: {job.title} - {job.company or ''}".rstrip(" -"), "",
             f"Repair call used: {'yes' if outcome.repaired else 'no'}. "
             f"Bullets reverted to master text: {len(outcome.fallback)}.", "",
             "## Summary", "", f"- **Master:** {master.summary or '-'}",
             f"- **Tailored:** {t.summary or '-'}", "", "## Skills", ""]
    lines += [f"- **{g}:** {', '.join(v)}" for g, v in t.skills.items()] or ["_none_"]
    used = {term_key(s) for v in t.skills.values() for s in v}
    omitted = [s for v in master.skills.values() for s in v if term_key(s) not in used]
    lines += ["", f"Master skills left out: {', '.join(omitted) or '-'}", ""]
    for section in SECTIONS:
        known = _section_entries(master, section)
        chosen = {e.source_id: e for e in getattr(t, section)}
        if not known:
            continue
        lines += [f"## {section.title()}", ""]
        for eid, e in known.items():
            lines += [f"### {_entry_header(e)}", ""]
            if eid not in chosen:
                lines += ["_entry dropped_", ""]
                continue
            lines += ["| Id | Master | Tailored | Status |", "|---|---|---|---|"]
            used_ids = set()
            for b in chosen[eid].bullets:
                used_ids.add(b.source_id)
                src = e.bullets[[x.id for x in e.bullets].index(b.source_id)]
                status = (f"fallback: {outcome.fallback[b.source_id]}"
                          if b.source_id in outcome.fallback
                          else "unchanged" if b.text == src.text else "reworded")
                lines.append(f"| {b.source_id} | {_cell(src.text)} | {_cell(b.text)} | "
                             f"{_cell(status)} |")
            dropped = [b.id for b in e.bullets if b.id not in used_ids]
            lines += ["", f"Dropped: {', '.join(dropped) or '-'}", ""]
    lines += ["## Warnings", ""]
    lines += [f"- {w}" for w in [*outcome.warnings, *letter_warnings]] or ["_none_"]
    lines += ["", "## Cover letter facts", ""]
    lines += [f"- {f.claim} ({f.source_url})" for f in letter.facts_used] or ["_none_"]
    return "\n".join(lines).rstrip() + "\n"


def render(out_dir: str | Path, job: JobPosting, master: MasterResume, outcome: TailorOutcome,
           letter: CoverLetter, letter_warnings: list[str] | None = None) -> list[Path]:
    """Write resume.tex, cover_letter.tex and changes.md into ``out_dir``; return the paths."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    env = make_env()
    files = {
        "resume.tex": env.get_template("resume.tex.j2").render(
            **resume_context(master, outcome.resume)),
        "cover_letter.tex": env.get_template("cover_letter.tex.j2").render(
            **letter_context(master, job, letter)),
        "changes.md": render_changes_md(job, master, outcome, letter, letter_warnings or []),
    }
    paths = []
    for name, text in files.items():
        path = out / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return paths


# ---- compile and zip -------------------------------------------------------


_PAGES = re.compile(r"Output written on\s+(\S+?\.pdf)\s+\((\d+)\s+pages?")


def parse_page_count(log_text: str) -> dict[str, int]:
    """Map each PDF named in a LaTeX log to its page count."""
    # pdflatex wraps log lines at 79 characters; join them before matching.
    joined = log_text.replace("\r\n", "\n").replace("\n", "")
    return {Path(m.group(1).strip('"')).name: int(m.group(2)) for m in _PAGES.finditer(joined)}


@dataclass
class CompileResult:
    """Page counts per PDF and any warnings from ``compile_pdf``."""

    pages: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def compile_pdf(out_dir: str | Path,
                runner: Callable[..., subprocess.CompletedProcess] = subprocess.run
                ) -> CompileResult | None:
    """Run latexmk on each .tex file in ``out_dir``; None if latexmk is not installed."""
    exe = shutil.which("latexmk")
    if exe is None:
        log.warning("latexmk not found; upload overleaf.zip to Overleaf instead")
        return None
    folder = Path(out_dir)
    result = CompileResult()
    for name in TEX_FILES:
        if not (folder / name).is_file():
            continue
        try:
            proc = runner([exe, "-pdf", "-interaction=nonstopmode", "-halt-on-error", name],
                          cwd=str(folder), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=COMPILE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            result.warnings.append(f"{name}: latexmk timed out after {COMPILE_TIMEOUT_S}s")
            continue
        log_path = folder / (Path(name).stem + ".log")
        log_text = log_path.read_text(encoding="utf-8", errors="replace") \
            if log_path.is_file() else ""
        if proc.returncode != 0:
            result.warnings.append(f"{name}: latexmk failed (exit {proc.returncode}); "
                                   f"see {log_path}")
        result.pages.update(parse_page_count(log_text))
    pages = result.pages.get("resume.pdf")
    if pages is not None and pages > 1:
        result.warnings.append(f"resume.pdf has {pages} pages; aim for 1")
    for w in result.warnings:
        log.warning(w)
    return result


def make_overleaf_zip(out_dir: str | Path) -> Path:
    """Write ``overleaf.zip`` with the .tex files (Overleaf: New Project > Upload Project)."""
    folder = Path(out_dir)
    target = folder / "overleaf.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in TEX_FILES:
            if (folder / name).is_file():
                zf.write(folder / name, arcname=name)
    return target


# ---- pipeline --------------------------------------------------------------


@dataclass
class DocsResult:
    """Everything ``run_docs`` produced."""

    out_dir: Path
    outcome: TailorOutcome
    letter: CoverLetter
    letter_warnings: list[str]
    files: list[Path]


def _job_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise KeyError(f"no job for slug {slug!r}")
    return row[0]


def run_docs(conn: sqlite3.Connection, cfg: Config, llm: LLM, slug: str,
             master_path: str | Path | None = None,
             contribution: str | None = None) -> DocsResult:
    """Tailor, validate and render documents for job ``slug`` into runs/<slug>/.

    Saves 'resume' (TailoredResume) and 'cover_letter' (CoverLetter) artifacts.
    """
    job = inputs.get_job(conn, slug)
    job_id = _job_id(conn, slug)
    master = inputs.load_master(master_path or cfg.root / "data" / "master_resume.yaml")
    gaps = db.latest_artifact(conn, job_id, "gaps", GapReport)
    if gaps is None:
        log.warning("no gaps artifact for %s; run 'cieea gaps %s' for better keywords", slug, slug)
    research = db.latest_artifact(conn, job_id, "research", ResearchReport)

    outcome = tailor_validated(llm, job, gaps, master)
    db.save_artifact(conn, job_id, "resume", outcome.resume)
    letter, letter_warnings = letter_validated(llm, job, research, outcome.resume, master,
                                               contribution)
    db.save_artifact(conn, job_id, "cover_letter", letter)

    out_dir = cfg.paths.runs / slug
    files = render(out_dir, job, master, outcome, letter, letter_warnings)
    log.info("Wrote documents for %s -> %s", slug, out_dir)
    return DocsResult(out_dir, outcome, letter, letter_warnings, files)
