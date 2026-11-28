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
