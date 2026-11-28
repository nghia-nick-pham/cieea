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
