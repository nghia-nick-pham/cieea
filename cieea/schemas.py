"""Data contracts (pydantic v2). Every LLM JSON reply is validated against these."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# ---- job posting -----------------------------------------------------------

RequirementKind = Literal["skill", "experience", "education", "certification", "soft", "other"]


class Requirement(BaseModel):
    """One requirement line from a job posting."""

    text: str
    kind: RequirementKind = "other"
    must_have: bool = True
    keywords: list[str] = Field(default_factory=list)


class JobPosting(BaseModel):
    """A structured job posting extracted from pasted text."""

    title: str
    company: str | None = None
    location: str | None = None
    url: str | None = None
    company_website: str | None = None
    seniority: str | None = None
    summary: str | None = None
    responsibilities: list[str] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)


# ---- master resume ---------------------------------------------------------


class Bullet(BaseModel):
    """One resume bullet with a stable id (e.g. ``exp1.b2``)."""

    id: str
    text: str
    skills: list[str] = Field(default_factory=list)


class ResumeEntry(BaseModel):
    """An experience, project or education entry with a stable id (e.g. ``exp1``)."""

    id: str
    title: str | None = None
    org: str | None = None
    location: str | None = None
    start: str | None = None
    end: str | None = None
    bullets: list[Bullet] = Field(default_factory=list)

    @field_validator("start", "end", mode="before")
    @classmethod
    def _date_to_str(cls, value: object) -> object:
        """YAML may load ``2022`` as int or ``2022-06-01`` as a date; keep strings."""
        if isinstance(value, dt.date):
            return value.strftime("%Y-%m")
        if isinstance(value, int):
            return str(value)
        return value


class MasterResume(BaseModel):
    """The reviewed master copy of the candidate's resume (data/master_resume.yaml)."""

    name: str
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    links: dict[str, str] = Field(default_factory=dict)
    summary: str | None = None
    skills: dict[str, list[str]] = Field(default_factory=dict)
    experience: list[ResumeEntry] = Field(default_factory=list)
    projects: list[ResumeEntry] = Field(default_factory=list)
    education: list[ResumeEntry] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)

    def entries(self) -> list[ResumeEntry]:
        """Return experience, projects and education entries in order."""
        return [*self.experience, *self.projects, *self.education]

    def all_bullets(self) -> dict[str, Bullet]:
        """Return every bullet keyed by its id."""
        return {b.id: b for entry in self.entries() for b in entry.bullets}

    def all_skills(self) -> set[str]:
        """Return lowercased skills from the skills section and every bullet."""
        skills = {s for group in self.skills.values() for s in group}
        skills.update(s for b in self.all_bullets().values() for s in b.skills)
        return {s.strip().lower() for s in skills if s.strip()}


# ---- company research ------------------------------------------------------


class Page(BaseModel):
    """One crawled company web page with cleaned text and detected evidence."""

    url: str
    title: str | None = None
    text: str = ""
    techs: list[str] = Field(default_factory=list)
    github_links: list[str] = Field(default_factory=list)


# ---- GitHub evidence -------------------------------------------------------


class OrgCandidate(BaseModel):
    """A possible GitHub org/user for a company; the user confirms one, nothing is auto-picked."""

    login: str
    source: Literal["website", "search"]
    type: str | None = None
    name: str | None = None
    description: str | None = None
    public_repos: int | None = None
    html_url: str


class RepoSummary(BaseModel):
    """One public repo as listed for an org (input to pre-ranking)."""

    full_name: str
    name: str
    description: str | None = None
    topics: list[str] = Field(default_factory=list)
    language: str | None = None
    stars: int = 0
    pushed_at: str | None = None
    archived: bool = False
    default_branch: str = "main"
    html_url: str


class EvidenceFile(BaseModel):
    """A repo path plus its github.com blob URL."""

    path: str
    url: str


class Manifest(BaseModel):
    """A parsed dependency manifest."""

    path: str
    ecosystem: str
    url: str
    dependencies: list[str] = Field(default_factory=list)


class Commit(BaseModel):
    """A recent commit (first line of the message only)."""

    sha: str
    date: str | None = None
    author: str | None = None
    message: str = ""


class Contributor(BaseModel):
    """A top contributor (public GitHub fields only)."""

    login: str
    contributions: int = 0
    profile_url: str


class NewcomerIssue(BaseModel):
    """An open issue labelled for newcomers."""

    number: int
    title: str
    url: str
    labels: list[str] = Field(default_factory=list)


class Release(BaseModel):
    """A published release."""

    tag: str
    name: str | None = None
    published_at: str | None = None
    url: str | None = None


class Deployment(BaseModel):
    """A GitHub deployment record."""

    environment: str | None = None
    created_at: str | None = None


class RepoEvidence(BaseModel):
    """Deterministic engineering evidence for one repo; every file claim links to code."""

    full_name: str
    url: str
    description: str | None = None
    default_branch: str = "main"
    topics: list[str] = Field(default_factory=list)
    stars: int = 0
    archived: bool = False
    pushed_at: str | None = None
    languages: dict[str, int] = Field(default_factory=dict)
    manifests: list[Manifest] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    techs: list[str] = Field(default_factory=list)
    test_files: list[EvidenceFile] = Field(default_factory=list)
    test_file_count: int = 0
    test_frameworks: list[str] = Field(default_factory=list)
    ci_files: list[EvidenceFile] = Field(default_factory=list)
    deploy_files: list[EvidenceFile] = Field(default_factory=list)
    contribution_files: list[EvidenceFile] = Field(default_factory=list)
    has_cla: bool = False
    recent_commits: list[Commit] = Field(default_factory=list)
    commits_last_90d: int = 0
    contributors: list[Contributor] = Field(default_factory=list)
    newcomer_issues: list[NewcomerIssue] = Field(default_factory=list)
    releases: list[Release] = Field(default_factory=list)
    deployments: list[Deployment] = Field(default_factory=list)
    matched_job_terms: list[str] = Field(default_factory=list)
    relevance_score: float = 0.0
    tree_truncated: bool = False
    scanned_at: str | None = None


# ---- research synthesis (Phase 2c) -----------------------------------------


class CompanyProfile(BaseModel):
    """A company profile built only from crawled pages and pasted text."""

    name: str
    website: str | None = None
    about: str | None = None
    products: list[str] = Field(default_factory=list)
    business_flows: list[str] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    engineering_signals: list[str] = Field(default_factory=list)
    github_orgs: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)


class JobAlignmentItem(BaseModel):
    """One job responsibility/requirement matched to company and repo evidence."""

    job_item: str
    company_evidence: str = "no public evidence"
    repo: str | None = None
    evidence_url: str | None = None


class ContributionIdea(BaseModel):
    """A small, useful open-source contribution that exercises job skills."""

    repo: str
    idea: str
    why_relevant: str
    effort: Literal["S", "M", "L"] = "M"
    url: str | None = None


class AlignmentResult(BaseModel):
    """Job alignment against company evidence plus up to 6 contribution ideas."""

    job_alignment: list[JobAlignmentItem] = Field(default_factory=list)
    contribution_ideas: list[ContributionIdea] = Field(default_factory=list)

    @field_validator("contribution_ideas", mode="after")
    @classmethod
    def _at_most_six(cls, value: list[ContributionIdea]) -> list[ContributionIdea]:
        """Keep the first 6 ideas; the prompt asks for at most 6."""
        return value[:6]


class ResearchReport(BaseModel):
    """The 'research' artifact: profile, scanned repos and (optional) alignment."""

    company: CompanyProfile
    repos: list[RepoEvidence] = Field(default_factory=list)
    alignment: AlignmentResult | None = None
    tech_sources: dict[str, list[str]] = Field(default_factory=dict)


# ---- gap analysis (Phase 3) ------------------------------------------------

GapStatus = Literal["strong", "partial", "missing"]
GapAction = Literal["reword", "add_project", "contribute_oss", "certification", "learn"]
Verdict = Literal["certify_or_upskill_first", "rewrite_plus_evidence", "rewrite_only"]


class GapItem(BaseModel):
    """How well the candidate meets one job requirement, and what to do about it."""

    requirement: str
    must_have: bool = True
    kind: RequirementKind = "other"
    status: GapStatus
    resume_evidence: list[str] = Field(default_factory=list)
    action: GapAction
    detail: str = ""
    priority: int = Field(default=2, ge=1, le=3)


class CertSuggestion(BaseModel):
    """A certification from the allowed list, with the reason it helps."""

    name: str
    why: str


class GapJudgment(BaseModel):
    """The LLM's reply for gap analysis (score and verdict are computed in Python)."""

    items: list[GapItem] = Field(default_factory=list)
    suggested_certifications: list[CertSuggestion] = Field(default_factory=list)
    keywords_to_surface: list[str] = Field(default_factory=list)


class GapReport(BaseModel):
    """The 'gaps' artifact: deterministic score, judged items and rule-based verdict."""

    match_score: int
    items: list[GapItem] = Field(default_factory=list)
    verdict: Verdict
    verdict_reason: str
    suggested_certifications: list[CertSuggestion] = Field(default_factory=list)
    keywords_to_surface: list[str] = Field(default_factory=list)
    bonus_terms: list[str] = Field(default_factory=list)
    missing_terms: list[str] = Field(default_factory=list)


# ---- documents (Phase 4) ---------------------------------------------------


class TailoredBullet(BaseModel):
    """A reworded bullet; ``source_id`` names the master bullet that supports it."""

    source_id: str
    text: str


class TailoredEntry(BaseModel):
    """A selected experience/project entry (``source_id`` = master entry id)."""

    source_id: str
    bullets: list[TailoredBullet] = Field(default_factory=list)


class TailoredResume(BaseModel):
    """The 'resume' artifact: a job-specific selection and rewording of the master resume."""

    summary: str = ""
    skills: dict[str, list[str]] = Field(default_factory=dict)
    experience: list[TailoredEntry] = Field(default_factory=list)
    projects: list[TailoredEntry] = Field(default_factory=list)
    include_education_ids: list[str] = Field(default_factory=list)


class FactUsed(BaseModel):
    """A company fact cited in the cover letter, with the URL it came from."""

    claim: str
    source_url: str


class CoverLetter(BaseModel):
    """The 'cover_letter' artifact."""

    recipient: str = Field(default="Hiring Team", description="who the letter is addressed to")
    opening: str = Field(default="", description="salutation line, e.g. 'Dear Hiring Team,'")
    body: list[str] = Field(default_factory=list, description="3-4 body paragraphs")
    closing: str = Field(default="", description="sign-off, e.g. 'Sincerely,'")
    facts_used: list[FactUsed] = Field(default_factory=list)

    def text(self) -> str:
        """Return the letter's prose (opening, body, closing) joined by blank lines."""
        return "\n\n".join(p for p in [self.opening, *self.body, self.closing] if p)


# ---- application packet (Phase 5) ------------------------------------------


class Profile(BaseModel):
    """The user's standard answers (data/profile.yaml). None means 'answer it yourself'."""

    work_authorization: str | None = None
    needs_sponsorship: bool | None = None
    earliest_start: str | None = None
    relocation: str | None = None
    salary_expectation: str | None = None
    links: dict[str, str] = Field(default_factory=dict)

    @field_validator("salary_expectation", "earliest_start", mode="before")
    @classmethod
    def _num_to_str(cls, value: object) -> object:
        """YAML may load ``120000`` as an int; keep it as the user wrote it."""
        return str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) \
            else value


class ScreeningAnswer(BaseModel):
    """One application screening question and its draft answer."""

    question: str
    answer: str


class ScreeningAnswers(BaseModel):
    """The LLM's reply for screening questions (same order as asked)."""

    answers: list[ScreeningAnswer] = Field(default_factory=list)


class Packet(BaseModel):
    """The 'packet' artifact: what packet.md was rendered from."""

    ats: str | None = None
    channel: str
    channel_reason: str
    keywords_found: list[str] = Field(default_factory=list)
    keywords_missing: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    screening: list[ScreeningAnswer] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


# ---- networking (Phase 6) --------------------------------------------------


class ContactTarget(BaseModel):
    """A kind of person worth contacting, with a search link and a draft note (never sent)."""

    category: str
    who: str
    why: str
    find_url: str
    alt_url: str | None = None
    github_url: str | None = None
    note_draft: str | None = None


class ConnectionNotes(BaseModel):
    """The LLM's reply: one connection note per target, same order."""

    notes: list[str] = Field(default_factory=list)


class ContactList(BaseModel):
    """The 'contacts' artifact: ranked targets plus warnings."""

    targets: list[ContactTarget] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
