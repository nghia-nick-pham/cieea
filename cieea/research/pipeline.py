"""Phase 2c: turn crawled pages, pasted text and repo evidence into a ResearchReport.

Everything is deterministic except two LLM calls (extract: company profile,
analyze: job alignment + contribution ideas); ``use_llm=False`` skips both.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from cieea import db, inputs
from cieea.llm import LLM
from cieea.prompts import ALIGN, COMPANY_PROFILE
from cieea.research import github, social, web
from cieea.research.http import Fetcher
from cieea.schemas import (
    AlignmentResult, CompanyProfile, JobPosting, OrgCandidate, Page, RepoEvidence,
    ResearchReport,
)

log = logging.getLogger(__name__)

MATERIAL_CAP = 25_000   # website + pasted text sent to the extract call
TOP_REPOS = 8           # repos sent to the analyze call
JOB_CAP = 6_000         # condensed job JSON in ALIGN
PROFILE_CAP = 6_000     # company profile JSON in ALIGN
REPOS_CAP = 16_000      # condensed repo JSON in ALIGN
PRERANK_TOP = 15        # repos deep-scanned per run


# ---- condensing (0 tokens) -------------------------------------------------


def condense_material(pages: Iterable[Page], pasted: str, cap: int = MATERIAL_CAP) -> str:
    """Join page texts (each under a ``## <url>`` header) and pasted text, capped at ``cap``."""
    parts = [f"## {p.url}\n{p.text}" for p in pages if p.text]
    if pasted:
        parts.append(f"## pasted by the user (LinkedIn/Facebook/notes)\n{pasted}")
    return "\n\n".join(parts)[:cap]


def condense_job(posting: JobPosting, cap: int = JOB_CAP) -> str:
    """Return the job's title, responsibilities, requirements and stack as compact JSON."""
    data = {
        "title": posting.title,
        "company": posting.company,
        "responsibilities": posting.responsibilities,
        "requirements": [{"text": r.text, "must_have": r.must_have} for r in posting.requirements],
        "tech_stack": posting.tech_stack,
    }
    return _dumps(data)[:cap]


def condense_repo(ev: RepoEvidence) -> dict[str, Any]:
    """Return only the fields the guide allows in the analyze prompt."""
    top_langs = sorted(ev.languages.items(), key=lambda kv: -kv[1])[:3]
    return {
        "full_name": ev.full_name,
        "description": ev.description,
        "languages": [name for name, _ in top_langs],
        "matched_job_terms": ev.matched_job_terms,
        "test_frameworks": ev.test_frameworks,
        "ci_files": [f.url for f in ev.ci_files],
        "deploy_files": [f.url for f in ev.deploy_files[:5]],
        "commits_last_90d": ev.commits_last_90d,
        "newcomer_issues": [{"title": i.title, "url": i.url} for i in ev.newcomer_issues[:3]],
    }


def condense_repos(repos: Iterable[RepoEvidence], top: int = TOP_REPOS,
                   cap: int = REPOS_CAP) -> str:
    """Condense the top ``top`` repos to JSON, dropping trailing repos to stay under ``cap``."""
    items = [condense_repo(r) for r in list(repos)[:top]]
    while items and len(_dumps(items)) > cap:
        items.pop()
    return _dumps(items)


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def job_terms(posting: JobPosting) -> list[str]:
    """Return the job's tech stack plus requirement keywords, deduplicated in order."""
    terms = [*posting.tech_stack, *(k for r in posting.requirements for k in r.keywords)]
    return list(dict.fromkeys(t for t in terms if t.strip()))


def tech_sources(pages: Iterable[Page]) -> dict[str, list[str]]:
    """Map each tech detected on the website to the page URLs that mention it."""
    out: dict[str, list[str]] = {}
    for tech, url in web.tech_evidence(list(pages)):
        urls = out.setdefault(tech, [])
        if url not in urls:
            urls.append(url)
    return dict(sorted(out.items()))


# ---- deterministic fallbacks and checks ------------------------------------


def basic_profile(company: str, site: str, pages: list[Page], orgs: list[str]) -> CompanyProfile:
    """A profile built without the LLM: only detected techs and crawled URLs."""
    return CompanyProfile(
        name=company, website=site,
        tech_stack=sorted({t for p in pages for t in p.techs}),
        github_orgs=list(orgs), sources=[p.url for p in pages],
    )


def _repo_prefixes(repos: Iterable[RepoEvidence]) -> dict[str, str]:
    return {r.full_name.lower(): f"https://github.com/{r.full_name}".lower() for r in repos}


def _links_into(url: str | None, prefixes: Iterable[str]) -> bool:
    if not url:
        return False
    low = url.lower()
    return any(low == p or low.startswith(p + "/") for p in prefixes)


def check_alignment(result: AlignmentResult, repos: list[RepoEvidence]) -> AlignmentResult:
    """Clear evidence/idea URLs that do not point into a scanned repo (no invented links)."""
    prefixes = list(_repo_prefixes(repos).values())
    for item in result.job_alignment:
        if item.evidence_url and not _links_into(item.evidence_url, prefixes):
            log.warning("dropping unverified evidence_url %s", item.evidence_url)
            item.evidence_url = None
    for idea in result.contribution_ideas:
        if idea.url and not _links_into(idea.url, prefixes):
            log.warning("dropping unverified contribution url %s", idea.url)
            idea.url = None
    return result


# ---- persistence -----------------------------------------------------------


def upsert_company(conn: sqlite3.Connection, profile: CompanyProfile) -> int:
    """Insert or update the companies row for ``profile``; return its id."""
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    with conn:
        conn.execute(
            """INSERT INTO companies (name, website, github_orgs, profile, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET
                 website = excluded.website, github_orgs = excluded.github_orgs,
                 profile = excluded.profile, updated_at = excluded.updated_at""",
            (profile.name, profile.website, json.dumps(profile.github_orgs),
             profile.model_dump_json(), now),
        )
    return conn.execute("SELECT id FROM companies WHERE name = ?", (profile.name,)).fetchone()[0]


def _job_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise KeyError(f"no job for slug {slug!r}")
    return row[0]


# ---- pipeline --------------------------------------------------------------


def find_org_candidates(conn: sqlite3.Connection, fetcher: Fetcher, slug: str,
                        site: str) -> list[OrgCandidate]:
    """Crawl ``site`` and return GitHub org candidates for the job's company (none picked)."""
    posting = inputs.get_job(conn, slug)
    pages = web.crawl_company(fetcher, site)
    links = list(dict.fromkeys(link for p in pages for link in p.github_links))
    return github.find_orgs(fetcher, posting.company or slug, links)


def scan_org_repos(conn: sqlite3.Connection, fetcher: Fetcher, orgs: Iterable[str],
                   terms: list[str], company_id: int | None,
                   now: dt.datetime | None = None) -> list[RepoEvidence]:
    """List, pre-rank and deep-scan repos of the confirmed orgs; best relevance first."""
    listed = [r for org in orgs for r in github.list_repos(fetcher, org, now=now)]
    ranked = [r for r, _ in github.prerank(listed, terms, top_n=PRERANK_TOP, now=now)]
    scanned = github.scan_repos(conn, fetcher, ranked, terms, company_id=company_id, now=now)
    return sorted(scanned, key=lambda e: (-e.relevance_score, e.full_name))


def run_research(conn: sqlite3.Connection, llm: LLM, fetcher: Fetcher, slug: str, site: str,
                 orgs: Iterable[str], use_llm: bool = True, *,
                 now: dt.datetime | None = None) -> ResearchReport:
    """Research the company behind job ``slug``; save a 'research' artifact and research.md.

    Crawl + pasted text -> condensed material (25,000 chars) -> extract call;
    scan repos -> top 8 condensed -> analyze call. ``use_llm=False`` skips both calls.
    """
    cfg = fetcher.cfg
    orgs = list(dict.fromkeys(o.strip() for o in orgs if o.strip()))
    posting = inputs.get_job(conn, slug)
    job_id = _job_id(conn, slug)
    company = posting.company or slug

    pages = web.crawl_company(fetcher, site)
    pasted = social.load_pasted(inputs.slugify(company), cfg.root / "data" / "companies")
    profile = basic_profile(company, site, pages, orgs)
    if use_llm:
        material = condense_material(pages, pasted)
        profile = llm.structured("extract", COMPANY_PROFILE.format(
            company=company, material=material), CompanyProfile)
        profile.website = profile.website or site
        profile.github_orgs = orgs  # user-confirmed, never model-guessed
    company_id = upsert_company(conn, profile)

    repos = scan_org_repos(conn, fetcher, orgs, job_terms(posting), company_id, now=now)
    alignment = None
    if use_llm:
        prompt = ALIGN.format(
            job=condense_job(posting),
            company=profile.model_dump_json(exclude_none=True)[:PROFILE_CAP],
            repos=condense_repos(repos))
        alignment = check_alignment(llm.structured("analyze", prompt, AlignmentResult), repos)

    report = ResearchReport(company=profile, repos=repos, alignment=alignment,
                            tech_sources=tech_sources(pages))
    version = db.save_artifact(conn, job_id, "research", report)
    out = write_research_md(report, posting, cfg.paths.runs / slug / "research.md")
    log.info("Saved research for %s (artifact version %d) -> %s", slug, version, out)
    return report


# ---- markdown --------------------------------------------------------------


def _cell(value: Any) -> str:
    return str(value if value not in (None, "") else "-").replace("|", "\\|").replace("\n", " ")


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return lines


def _link(text: str, url: str | None) -> str:
    return f"[{_cell(text)}]({url})" if url else _cell(text)


def _stack_rows(report: ResearchReport) -> list[list[str]]:
    sources: dict[str, list[str]] = {t: list(u) for t, u in report.tech_sources.items()}
    for repo in report.repos:
        for tech in repo.techs:
            sources.setdefault(tech, []).append(repo.url)
    for tech in report.company.tech_stack:
        sources.setdefault(tech, [])
    rows = []
    for tech in sorted(sources, key=str.lower):
        urls = list(dict.fromkeys(sources[tech]))
        links = ", ".join(f"<{u}>" for u in urls[:4]) or "company profile"
        rows.append([_cell(tech), links])
    return rows


def _files_cell(files: list[Any], limit: int = 3) -> str:
    if not files:
        return "-"
    cell = ", ".join(_link(f.path, f.url) for f in files[:limit])
    return cell + (f" (+{len(files) - limit})" if len(files) > limit else "")


def _repo_rows(repos: list[RepoEvidence]) -> list[list[str]]:
    rows = []
    for r in repos:
        langs = [n for n, _ in sorted(r.languages.items(), key=lambda kv: -kv[1])[:3]]
        tests = f"{r.test_file_count} files" + (
            f" ({', '.join(r.test_frameworks)})" if r.test_frameworks else "")
        if r.test_files:
            tests = _link(tests, r.test_files[0].url)
        issues = ", ".join(_link(f"#{i.number}", i.url) for i in r.newcomer_issues[:3]) or "-"
        name = r.full_name + (" (archived)" if r.archived else "")
        rows.append([_link(name, r.url), f"{r.relevance_score:.1f}", _cell(", ".join(langs)),
                     _cell(", ".join(r.matched_job_terms)), tests, _files_cell(r.ci_files),
                     _files_cell(r.deploy_files), str(r.commits_last_90d), issues])
    return rows


def render_research_md(report: ResearchReport, posting: JobPosting) -> str:
    """Render the report as Markdown with tables and evidence links."""
    c = report.company
    lines = [f"# Research: {c.name}", "", f"For: {posting.title}", ""]
    lines += ["## Company summary", ""]
    if c.website:
        lines.append(f"Website: <{c.website}>")
    if c.github_orgs:
        lines.append("GitHub: " + ", ".join(f"<https://github.com/{o}>" for o in c.github_orgs))
    lines += ["", c.about or "_No LLM summary (deterministic report)._", ""]
    for title, items in (("Products", c.products), ("Business flows", c.business_flows),
                         ("Engineering signals", c.engineering_signals)):
        if items:
            lines += [f"### {title}", "", *(f"- {i}" for i in items), ""]

    lines += ["## Tech stack", ""]
    stack = _stack_rows(report)
    lines += (_table(["Tech", "Sources"], stack) if stack else ["_None detected._"]) + [""]

    lines += ["## Repo evidence", ""]
    if report.repos:
        lines += _table(["Repo", "Score", "Languages", "Matched job terms", "Tests", "CI",
                         "Deploy", "Commits 90d", "Newcomer issues"], _repo_rows(report.repos))
    else:
        lines.append("_No repos scanned._")
    lines.append("")

    a = report.alignment
    lines += ["## Job alignment", ""]
    if a and a.job_alignment:
        lines += _table(["Job item", "Company evidence", "Repo", "Evidence"], [
            [_cell(i.job_item), _cell(i.company_evidence), _cell(i.repo),
             _link("link", i.evidence_url) if i.evidence_url else "no public evidence"]
            for i in a.job_alignment])
    else:
        lines.append("_Not generated (run without --no-llm)._")
    lines += ["", "## Contribution ideas", ""]
    if a and a.contribution_ideas:
        lines += _table(["Repo", "Idea", "Effort", "Why relevant", "Link"], [
            [_cell(i.repo), _cell(i.idea), i.effort, _cell(i.why_relevant),
             _link("link", i.url) if i.url else "-"]
            for i in a.contribution_ideas])
    else:
        lines.append("_Not generated (run without --no-llm)._")
    if c.sources:
        lines += ["", "## Sources", "", *(f"- <{s}>" for s in c.sources)]
    return "\n".join(lines).rstrip() + "\n"


def write_research_md(report: ResearchReport, posting: JobPosting, path: Path) -> Path:
    """Write ``render_research_md`` output to ``path``; return the path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_research_md(report, posting), encoding="utf-8")
    return path
