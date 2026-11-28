"""Phase 2c tests: research synthesis, prompt caps, report rendering and CLI. Offline only."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from cieea import cli, db
from cieea.config import Config, GithubConfig, LLMConfig, PathsConfig, WebConfig
from cieea.research import pipeline
from cieea.research.http import Fetcher
from cieea.schemas import (
    AlignmentResult, JobPosting, Page, RepoEvidence, Requirement, ResearchReport,
)
from fakes import FakeLLM, FakeResponse, FakeSession

FIX = Path(__file__).resolve().parent / "fixtures"
BASE = "https://www.acme.test"
API = "https://api.github.com"
NOW = dt.datetime(2026, 11, 27, tzinfo=dt.timezone.utc)
SLUG = "acme-robotics-senior-backend-engineer"

PROFILE = {
    "name": "Acme Robotics", "website": BASE, "about": "Builds warehouse robots.",
    "products": ["Fleet robots"], "business_flows": ["Customers lease robot fleets"],
    "tech_stack": ["Python", "PostgreSQL"],
    "engineering_signals": ["Runs 1,000 robots [https://www.acme.test/about]"],
    "github_orgs": ["made-up-org"], "sources": [BASE + "/about"],
}
ALIGNMENT = {
    "job_alignment": [
        {"job_item": "Python services", "company_evidence": "Python on careers page",
         "repo": "acmerobotics/fleet-api",
         "evidence_url": "https://github.com/acmerobotics/fleet-api/blob/main/pyproject.toml"},
        {"job_item": "Kubernetes", "company_evidence": "no public evidence",
         "repo": "acmerobotics/fleet-api", "evidence_url": "https://github.com/evil/fake/x"},
    ],
    "contribution_ideas": [
        {"repo": "acmerobotics/fleet-api", "idea": f"Add test {n}", "why_relevant": "pytest",
         "effort": "S", "url": "https://github.com/acmerobotics/fleet-api/issues/1"}
        for n in range(7)
    ],
}


@pytest.fixture
def cfg(tmp_path):
    return Config(
        llm=LLMConfig(models={"extract": "haiku", "analyze": "sonnet", "write": "sonnet"},
                      max_prompt_chars=60000),
        github=GithubConfig(token_env="CIEEA_TEST_GH_TOKEN"),
        web=WebConfig(user_agent="CIEEA-test/1.0", delay_s=0.0),
        paths=PathsConfig(db=tmp_path / "t.db", runs=tmp_path / "runs"), root=tmp_path,
    )


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.paths.db)
    db.migrate(c)
    posting = JobPosting(
        title="Senior Backend Engineer", company="Acme Robotics",
        responsibilities=["Design and run Python services on AWS"],
        requirements=[Requirement(text="Strong PostgreSQL", kind="skill",
                                  keywords=["PostgreSQL"]),
                      Requirement(text="Docker and CI/CD", kind="skill", keywords=["Docker"])],
        tech_stack=["Python", "FastAPI", "PostgreSQL", "Docker", "Kubernetes", "Go"],
    )
    job_id = db.upsert_job(c, SLUG, posting.title, posting.company)
    db.save_artifact(c, job_id, "job", posting)
    yield c
    c.close()


def all_routes() -> dict[str, FakeResponse]:
    html = {"content-type": "text/html; charset=utf-8"}
    pages = {"/": "home.html", "/about": "about.html", "/careers": "careers.html",
             "/privacy": "privacy.html", "/blog": "blog.html"}
    out = {BASE + p: FakeResponse(200, (FIX / "site" / n).read_text(encoding="utf-8"), html)
           for p, n in pages.items()}
    out[BASE + "/robots.txt"] = FakeResponse(
        200, (FIX / "site" / "robots.txt").read_text(encoding="utf-8"),
        {"content-type": "text/plain"})
    for name in ("org", "fleet-api", "dashboard"):
        recorded = json.loads((FIX / "github" / f"{name}.json").read_text(encoding="utf-8"))
        for path, body in recorded.items():
            text = body if isinstance(body, str) else json.dumps(body)
            out[API + path] = FakeResponse(200, text, {"Content-Type": "application/json",
                                                       "X-RateLimit-Remaining": "4000"})
    return out


@pytest.fixture
def fetcher(conn, cfg, monkeypatch):
    monkeypatch.delenv("CIEEA_TEST_GH_TOKEN", raising=False)
    return Fetcher(conn, cfg, session=FakeSession(all_routes()), sleep=lambda s: None,
                   clock=NOW.timestamp)


@pytest.fixture
def pasted(cfg):
    folder = cfg.root / "data" / "companies" / "acme-robotics"
    folder.mkdir(parents=True)
    (folder / "linkedin.txt").write_text("Acme Robotics: 200 employees.\n" + "x" * 20000,
                                         encoding="utf-8")


def fake_llm(conn, cfg, tmp_path):
    return FakeLLM(conn, cfg, [json.dumps(PROFILE), json.dumps(ALIGNMENT)],
                   workdir=tmp_path / "cwd")


def material_of(prompt: str) -> str:
    return re.search(r"<<<\n(.*)\n>>>", prompt, re.DOTALL).group(1)


def repos_of(prompt: str) -> list[dict]:
    line = re.search(r"GITHUB EVIDENCE \(condensed\): (.*)\n1\. job_alignment", prompt,
                     re.DOTALL).group(1)
    return json.loads(line)


# ---- full run --------------------------------------------------------------

def test_run_research_two_calls_under_caps(conn, cfg, fetcher, pasted, tmp_path):
    llm = fake_llm(conn, cfg, tmp_path)
    report = pipeline.run_research(conn, llm, fetcher, SLUG, BASE, ["acmerobotics"], now=NOW)

    assert len(llm.calls) == 2
    extract, analyze = llm.calls
    assert len(material_of(extract)) <= pipeline.MATERIAL_CAP
    assert "200 employees" in extract and BASE + "/about" in extract
    assert all(len(p) < cfg.llm.max_prompt_chars for p in llm.calls)
    repos = repos_of(analyze)
    assert 0 < len(repos) <= pipeline.TOP_REPOS
    assert set(repos[0]) == {"full_name", "description", "languages", "matched_job_terms",
                             "test_frameworks", "ci_files", "deploy_files", "commits_last_90d",
                             "newcomer_issues"}
    assert all(len(r["languages"]) <= 3 and len(r["deploy_files"]) <= 5
               and len(r["newcomer_issues"]) <= 3 for r in repos)
    assert len(re.search(r"GITHUB EVIDENCE \(condensed\): (.*)\n1\.", analyze,
                         re.DOTALL).group(1)) <= pipeline.REPOS_CAP

    assert report.repos[0].full_name == "acmerobotics/fleet-api"
    assert report.company.github_orgs == ["acmerobotics"]  # confirmed, not model-guessed
    good, bad = report.alignment.job_alignment
    assert good.evidence_url.endswith("fleet-api/blob/main/pyproject.toml")
    assert bad.evidence_url is None  # not inside a scanned repo
    assert len(report.alignment.contribution_ideas) == 6

    saved = db.latest_artifact(conn, pipeline._job_id(conn, SLUG), "research", ResearchReport)
    assert saved == report
    row = conn.execute("SELECT website, github_orgs FROM companies WHERE name = ?",
                       ("Acme Robotics",)).fetchone()
    assert row["website"] == BASE and json.loads(row["github_orgs"]) == ["acmerobotics"]
    assert conn.execute("SELECT company_id FROM repos WHERE full_name = ?",
                        ("acmerobotics/fleet-api",)).fetchone()[0] is not None


def test_rerun_uses_cache(conn, cfg, fetcher, pasted, tmp_path):
    llm = fake_llm(conn, cfg, tmp_path)
    pipeline.run_research(conn, llm, fetcher, SLUG, BASE, ["acmerobotics"], now=NOW)
    pipeline.run_research(conn, llm, fetcher, SLUG, BASE, ["acmerobotics"], now=NOW)
    assert len(llm.calls) == 2
    job_id = pipeline._job_id(conn, SLUG)
    assert conn.execute("SELECT MAX(version) FROM artifacts WHERE job_id = ? AND kind = ?",
                        (job_id, "research")).fetchone()[0] == 2


def test_no_llm_is_deterministic(conn, cfg, fetcher, tmp_path):
    llm = fake_llm(conn, cfg, tmp_path)
    report = pipeline.run_research(conn, llm, fetcher, SLUG, BASE, ["acmerobotics"],
                                   use_llm=False, now=NOW)
    assert llm.calls == []
    assert report.alignment is None
    assert report.company.sources and report.company.github_orgs == ["acmerobotics"]
    assert report.tech_sources  # techs detected on website pages
    md = (cfg.paths.runs / SLUG / "research.md").read_text(encoding="utf-8")
    assert "## Tech stack" in md and "## Repo evidence" in md
    assert "Not generated" in md
    assert "[acmerobotics/fleet-api](https://github.com/acmerobotics/fleet-api)" in md


def test_research_md_links(conn, cfg, fetcher, pasted, tmp_path):
    pipeline.run_research(conn, fake_llm(conn, cfg, tmp_path), fetcher, SLUG, BASE,
                          ["acmerobotics"], now=NOW)
    md = (cfg.paths.runs / SLUG / "research.md").read_text(encoding="utf-8")
    for heading in ("## Company summary", "## Tech stack", "## Repo evidence",
                    "## Job alignment", "## Contribution ideas"):
        assert heading in md
    assert "Builds warehouse robots." in md
    assert "(https://github.com/acmerobotics/fleet-api/blob/main/pyproject.toml)" in md
    assert "evil/fake" not in md
    assert "no public evidence" in md


def test_unknown_slug(conn, cfg, fetcher, tmp_path):
    with pytest.raises(KeyError):
        pipeline.run_research(conn, fake_llm(conn, cfg, tmp_path), fetcher, "nope", BASE, [])


# ---- condensing caps -------------------------------------------------------

def test_condense_material_cap():
    pages = [Page(url=f"{BASE}/p{n}", text="y" * 3000) for n in range(12)]
    out = pipeline.condense_material(pages, "z" * 8000)
    assert len(out) == pipeline.MATERIAL_CAP
    assert out.startswith(f"## {BASE}/p0\n")


def test_condense_repos_top_and_cap():
    repos = [RepoEvidence(full_name=f"o/r{n}", url=f"https://github.com/o/r{n}",
                          description="d" * 500) for n in range(12)]
    assert len(json.loads(pipeline.condense_repos(repos))) == pipeline.TOP_REPOS
    small = pipeline.condense_repos(repos, cap=1500)
    assert len(small) <= 1500 and 0 < len(json.loads(small)) < pipeline.TOP_REPOS


def test_alignment_keeps_six_ideas():
    assert len(AlignmentResult.model_validate(ALIGNMENT).contribution_ideas) == 6


# ---- CLI -------------------------------------------------------------------

def test_cli_parser():
    args = cli.build_parser().parse_args(
        ["research", SLUG, "--site", BASE, "--org", "a", "--org", "b", "--no-llm"])
    assert args.org == ["a", "b"] and args.no_llm and args.func is cli.cmd_research
    args = cli.build_parser().parse_args(["find-orgs", SLUG, "--site", BASE])
    assert args.func is cli.cmd_find_orgs and args.site == BASE


def test_find_org_candidates(conn, fetcher):
    found = pipeline.find_org_candidates(conn, fetcher, SLUG, BASE)
    logins = [c.login.lower() for c in found]
    assert logins[:2] == ["acmerobotics", "acme-labs"]
    assert found[0].source == "website"
