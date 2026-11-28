"""Phase 3: gap analysis of the master resume against a job posting.

Coverage, pre-status, bonus terms, validation and the verdict are plain Python;
one ``analyze`` LLM call judges each requirement and picks an action.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from cieea import db, inputs
from cieea.config import Config
from cieea.llm import LLM
from cieea.prompts import GAP_ACTION_RULES, GAPS
from cieea.research import techdetect
from cieea.schemas import (
    Bullet, CertSuggestion, GapItem, GapJudgment, GapReport, GapStatus, JobPosting,
    MasterResume, Requirement, ResearchReport, Verdict,
)

log = logging.getLogger(__name__)

MUST_WEIGHT = 2
NICE_WEIGHT = 1
BONUS_MIN_REPOS = 3
TOP_SIGNALS = 5
BULLET_CAP = 300        # chars per bullet text in the prompt
_KNOWN = set(techdetect.TAXONOMY) | set(techdetect.EXACT_CASE)


# ---- terms -----------------------------------------------------------------


def term_key(term: str) -> str:
    """Canonical, case-folded comparison key for a technology or keyword."""
    return techdetect.normalize(term).casefold()


def _text_terms(text: str) -> set[str]:
    return {term_key(t) for t in techdetect.detect(text)}


def _in_text(term: str, text: str) -> bool:
    """True if ``term`` is demonstrated in ``text`` (taxonomy match or literal word match)."""
    canonical = techdetect.normalize(term)
    if canonical.casefold() in _text_terms(text):
        return True
    if canonical in _KNOWN or not canonical:
        return False  # taxonomy terms rely on detect(), which handles exact-case words
    return re.search(rf"(?<!\w){re.escape(canonical)}(?!\w)", text, re.IGNORECASE) is not None


def job_term_weights(job: JobPosting) -> dict[str, tuple[str, int]]:
    """Map each job term key to (display name, weight): 2 must-have/tech_stack, 1 nice-to-have."""
    out: dict[str, tuple[str, int]] = {}

    def add(term: str, weight: int) -> None:
        if not term.strip():
            return
        key = term_key(term)
        name, old = out.get(key, (techdetect.normalize(term), 0))
        out[key] = (name, max(old, weight))

    for term in job.tech_stack:
        add(term, MUST_WEIGHT)
    for req in job.requirements:
        for term in req.keywords:
            add(term, MUST_WEIGHT if req.must_have else NICE_WEIGHT)
    return out


def resume_terms(master: MasterResume) -> set[str]:
    """Term keys from the skills section, bullet skill tags and techs detected in bullet text."""
    keys = {term_key(s) for s in master.all_skills()}
    for bullet in master.all_bullets().values():
        keys |= _text_terms(bullet.text)
    return keys


# ---- coverage (0 tokens) ---------------------------------------------------


@dataclass
class Coverage:
    """Deterministic coverage: score, one pre-classified item per requirement, term lists."""

    score: int
    items: list[GapItem] = field(default_factory=list)
    missing_terms: list[str] = field(default_factory=list)
    matched_terms: list[str] = field(default_factory=list)


def _priority(must_have: bool, status: GapStatus) -> int:
    if must_have and status == "missing":
        return 1
    if (must_have and status == "partial") or status == "missing":
        return 2
    return 3


def _default_action(status: GapStatus) -> str:
    return "add_project" if status == "missing" else "reword"


def classify_requirement(req: Requirement, master: MasterResume) -> GapItem:
    """Pre-status for one requirement: strong (in bullet text), partial, or missing."""
    bullets: list[Bullet] = list(master.all_bullets().values())
    keywords = list(dict.fromkeys(techdetect.normalize(k) for k in req.keywords if k.strip()))
    related = sorted(techdetect.detect(req.text) - set(keywords))
    if not keywords:
        keywords, related = related, []

    def item(status: GapStatus, ids: list[str], detail: str) -> GapItem:
        return GapItem(requirement=req.text, must_have=req.must_have, kind=req.kind,
                       status=status, resume_evidence=ids, action=_default_action(status),
                       detail=detail, priority=_priority(req.must_have, status))

    if not keywords:
        return item("partial", [], "not keyword-checkable; review manually")

    strong = [b.id for b in bullets if any(_in_text(k, b.text) for k in keywords)]
    if strong:
        return item("strong", strong, "demonstrated in bullet text")

    keys = {term_key(k) for k in keywords}
    tagged = [b.id for b in bullets if keys & {term_key(s) for s in b.skills}]
    in_skills = bool(keys & {term_key(s) for g in master.skills.values() for s in g})
    via_related = [b.id for b in bullets if any(_in_text(r, b.text) for r in related)]
    if tagged or in_skills or via_related:
        ids = [b.id for b in bullets if b.id in set(tagged) | set(via_related)]
        why = "listed as a skill, not shown in bullet text" if (tagged or in_skills) \
            else "only a related term appears in bullet text"
        return item("partial", ids, why)
    return item("missing", [], "not found in resume")


def coverage(job: JobPosting, master: MasterResume) -> Coverage:
    """Weighted keyword coverage (``round(100 * matched / total)``) plus per-requirement pre-status."""
    weights = job_term_weights(job)
    have = resume_terms(master)
    total = sum(w for _, w in weights.values())
    matched = sum(w for k, (_, w) in weights.items() if k in have)
    return Coverage(
        score=round(100 * matched / total) if total else 0,
        items=[classify_requirement(r, master) for r in job.requirements],
        missing_terms=[name for k, (name, _) in weights.items() if k not in have],
        matched_terms=[name for k, (name, _) in weights.items() if k in have],
    )


def bonus_terms(research: ResearchReport | None, master: MasterResume,
                job: JobPosting) -> list[str]:
    """Techs in >= 3 scanned company repos that the job does not mention but the resume has."""
    if research is None:
        return []
    counts: Counter[str] = Counter()
    names: dict[str, str] = {}
    for repo in research.repos:
        for key, tech in {term_key(t): t for t in repo.techs}.items():
            counts[key] += 1
            names.setdefault(key, techdetect.normalize(tech))
    job_text = " ".join([*(r.text for r in job.requirements), *job.responsibilities])
    omitted = set(job_term_weights(job)) | _text_terms(job_text)
    have = resume_terms(master)
    return sorted((names[k] for k, n in counts.items()
                   if n >= BONUS_MIN_REPOS and k not in omitted and k in have), key=str.lower)


# ---- certifications --------------------------------------------------------


def load_certs() -> dict[str, list[str]]:
    """Load the packaged curated certification list (cieea/data/certs.yaml)."""
    text = resources.files("cieea").joinpath("data/certs.yaml").read_text(encoding="utf-8")
    return {str(k): [str(c) for c in v] for k, v in (yaml.safe_load(text) or {}).items()}


def _cert_names(certs: dict[str, list[str]]) -> list[str]:
    return [c for group in certs.values() for c in group]


def _posting_text(job: JobPosting) -> str:
    return " ".join([job.summary or "", *job.responsibilities,
                     *(r.text for r in job.requirements)]).casefold()


# ---- the one LLM call ------------------------------------------------------


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _signals(research: ResearchReport | None, bonus: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"bonus_terms": bonus}
    if research is None:
        return out
    aligned = [a for a in (research.alignment.job_alignment if research.alignment else [])
               if a.evidence_url or a.company_evidence != "no public evidence"]
    if aligned:
        out["alignment"] = [{"job_item": a.job_item, "evidence": a.company_evidence,
                             "repo": a.repo, "url": a.evidence_url}
                            for a in aligned[:TOP_SIGNALS]]
    else:
        out["repos"] = [{"repo": r.full_name, "matched_job_terms": r.matched_job_terms}
                        for r in research.repos[:TOP_SIGNALS]]
    return out


def build_gaps_prompt(job: JobPosting, master: MasterResume, cov: Coverage,
                      research: ResearchReport | None, certs: dict[str, list[str]],
                      bonus: list[str]) -> str:
    """Fill GAPS with the condensed payload: requirements, cited bullets only, signals, certs."""
    reqs = [{"text": i.requirement, "must_have": i.must_have, "pre_status": i.status,
             "bullet_ids": i.resume_evidence} for i in cov.items]
    cited = {bid for i in cov.items for bid in i.resume_evidence}
    bullets = [f"{b.id}: {b.text[:BULLET_CAP]}" for b in master.all_bullets().values()
               if b.id in cited]
    return GAPS.format(
        requirements=_dumps(reqs),
        bullets="\n".join(bullets) or "(none)",
        missing=_dumps(cov.missing_terms),
        signals=_dumps(_signals(research, bonus)),
        certs=_dumps(_cert_names(certs)) + " (or a certification the requirements name)",
        action_rules=GAP_ACTION_RULES,
    )


def judge(llm: LLM, job: JobPosting, master: MasterResume, cov: Coverage,
          research: ResearchReport | None, certs: dict[str, list[str]],
          bonus: list[str]) -> GapJudgment:
    """One ``analyze`` call judging every requirement; the reply is validated as GapJudgment."""
    prompt = build_gaps_prompt(job, master, cov, research, certs, bonus)
    return llm.structured("analyze", prompt, GapJudgment)


# ---- validation ------------------------------------------------------------


def _req_key(text: str) -> str:
    return " ".join(text.split()).casefold()


def _check_item(item: GapItem, pre: GapItem, req: Requirement, known: dict[str, Bullet],
                warnings: list[str]) -> GapItem:
    ids = [i for i in dict.fromkeys(item.resume_evidence) if i in known]
    for bad in set(item.resume_evidence) - set(ids):
        warnings.append(f"dropped unknown bullet id {bad!r} for {req.text!r}")
    status = item.status
    if status == "strong" and not ids:
        if pre.status == "strong":
            ids = list(pre.resume_evidence)
        else:
            status = pre.status
            warnings.append(f"downgraded {req.text!r} to {status}: no valid bullet evidence")
    return item.model_copy(update={"requirement": req.text, "must_have": req.must_have,
                                   "kind": req.kind, "resume_evidence": ids, "status": status})


def validate_items(judgment: GapJudgment, master: MasterResume, certs: dict[str, list[str]],
                   job: JobPosting, cov: Coverage) -> tuple[GapJudgment, list[str]]:
    """Drop unknown bullet ids, unmatched items, disallowed certs and unearned keywords.

    Returns the cleaned judgment (one item per job requirement, in job order) and warnings.
    """
    warnings: list[str] = []
    known = master.all_bullets()
    index = {_req_key(r.text): n for n, r in enumerate(job.requirements)}
    chosen: dict[int, GapItem] = {}
    for item in judgment.items:
        n = index.get(_req_key(item.requirement))
        if n is None or n in chosen:
            warnings.append(f"dropped item for unknown or duplicate requirement "
                            f"{item.requirement!r}")
            continue
        chosen[n] = _check_item(item, cov.items[n], job.requirements[n], known, warnings)
    items = []
    for n, req in enumerate(job.requirements):
        if n not in chosen:
            warnings.append(f"no judgment for {req.text!r}; using keyword pre-status")
        items.append(chosen.get(n, cov.items[n]))

    allowed = {c.casefold() for c in _cert_names(certs)}
    posting = _posting_text(job)
    suggested: list[CertSuggestion] = []
    for cert in judgment.suggested_certifications:
        name = cert.name.strip().casefold()
        if name in {s.name.casefold() for s in suggested}:
            continue
        if name in allowed or (name and name in posting):
            suggested.append(cert)
        else:
            warnings.append(f"dropped certification not in certs.yaml or posting: {cert.name!r}")

    matched = {term_key(t) for t in cov.matched_terms}
    keywords: list[str] = []
    for kw in judgment.keywords_to_surface:
        name = techdetect.normalize(kw)
        if term_key(kw) not in matched:
            warnings.append(f"dropped keyword the resume does not support: {kw!r}")
        elif name not in keywords:
            keywords.append(name)

    for w in warnings:
        log.warning(w)
    return GapJudgment(items=items, suggested_certifications=suggested,
                       keywords_to_surface=keywords), warnings


# ---- verdict (rules, not the model) ----------------------------------------


def decide_verdict(items: list[GapItem], job: JobPosting) -> tuple[Verdict, str]:
    """Rule-based verdict; must_have and kind come from the job, not from the items."""
    reqs = {_req_key(r.text): r for r in job.requirements}

    def must(i: GapItem) -> bool:
        r = reqs.get(_req_key(i.requirement))
        return r.must_have if r else i.must_have

    def kind(i: GapItem) -> str:
        r = reqs.get(_req_key(i.requirement))
        return r.kind if r else i.kind

    missing = [i.requirement for i in items if must(i) and i.status == "missing"]
    certs = [i.requirement for i in items
             if must(i) and kind(i) == "certification" and i.status == "missing"]
    if certs:
        return "certify_or_upskill_first", "required certification missing: " + "; ".join(certs)
    if len(missing) >= 3:
        return "certify_or_upskill_first", f"{len(missing)} must-haves missing: " + \
            "; ".join(missing)
    if missing:
        return "rewrite_plus_evidence", f"{len(missing)} must-have(s) missing: " + \
            "; ".join(missing)
    needs = [i.requirement for i in items
             if must(i) and i.action in ("add_project", "contribute_oss")]
    if needs:
        return "rewrite_plus_evidence", "must-haves need new evidence: " + "; ".join(needs)
    return "rewrite_only", "every must-have is strong or partial"


# ---- pipeline --------------------------------------------------------------


def _job_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM jobs WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise KeyError(f"no job for slug {slug!r}")
    return row[0]


def run_gaps(conn: sqlite3.Connection, cfg: Config, llm: LLM | None, slug: str,
             master_path: str | Path | None = None, use_llm: bool = True) -> GapReport:
    """Analyse job ``slug``; save a 'gaps' artifact and write runs/<slug>/gaps.md.

    ``use_llm=False`` (or ``llm=None``) keeps the deterministic statuses with
    actions 'reword' for partial/strong and 'add_project' for missing.
    """
    job = inputs.get_job(conn, slug)
    job_id = _job_id(conn, slug)
    master = inputs.load_master(master_path or cfg.root / "data" / "master_resume.yaml")
    research = db.latest_artifact(conn, job_id, "research", ResearchReport)
    certs = load_certs()

    cov = coverage(job, master)
    bonus = bonus_terms(research, master, job)
    if use_llm and llm is not None:
        judgment, _ = validate_items(judge(llm, job, master, cov, research, certs, bonus),
                                     master, certs, job, cov)
    else:
        judgment = GapJudgment(items=cov.items, keywords_to_surface=cov.matched_terms)

    verdict, reason = decide_verdict(judgment.items, job)
    report = GapReport(
        match_score=cov.score, items=judgment.items, verdict=verdict, verdict_reason=reason,
        suggested_certifications=judgment.suggested_certifications,
        keywords_to_surface=judgment.keywords_to_surface, bonus_terms=bonus,
        missing_terms=cov.missing_terms,
    )
    version = db.save_artifact(conn, job_id, "gaps", report)
    out = cfg.paths.runs / slug / "gaps.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_gaps_md(report, title=f"{job.title} - {job.company or slug}"),
                   encoding="utf-8")
    log.info("Saved gaps for %s (artifact version %d) -> %s", slug, version, out)
    return report


# ---- markdown --------------------------------------------------------------


def _cell(value: Any) -> str:
    return str(value if value not in (None, "") else "-").replace("|", "\\|").replace("\n", " ")


def _bullets(title: str, values: list[str]) -> list[str]:
    return [f"## {title}", "", *(f"- {v}" for v in values or ["_none_"]), ""]


def render_gaps_md(report: GapReport, title: str | None = None) -> str:
    """Render score, verdict, a requirement table and actions sorted by priority."""
    lines = [f"# Gap analysis{': ' + title if title else ''}", "",
             f"**Match score:** {report.match_score}/100", "",
             f"**Verdict:** `{report.verdict}` - {report.verdict_reason}", "",
             "## Requirements", "",
             "| Requirement | Must | Status | Evidence | Action | Detail |",
             "|---|---|---|---|---|---|"]
    for i in report.items:
        lines.append("| " + " | ".join([
            _cell(i.requirement), "yes" if i.must_have else "no", i.status,
            _cell(", ".join(i.resume_evidence)), i.action, _cell(i.detail)]) + " |")
    lines += ["", "## Actions by priority", ""]
    for i in sorted(report.items, key=lambda x: (x.priority, not x.must_have)):
        lines.append(f"{i.priority}. **{i.action}** - {i.requirement}"
                     + (f" ({i.detail})" if i.detail else ""))
    lines.append("")
    lines += _bullets("Suggested certifications",
                      [f"{c.name} - {c.why}" for c in report.suggested_certifications])
    lines += _bullets("Keywords to surface", report.keywords_to_surface)
    lines += _bullets("Bonus terms (company repos, not in posting)", report.bonus_terms)
    lines += _bullets("Terms not found in resume", report.missing_terms)
    return "\n".join(lines).rstrip() + "\n"
