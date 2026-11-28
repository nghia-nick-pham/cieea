"""Phase 2b tests: GitHub org discovery, repo listing, pre-ranking and deep scan. Offline only."""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

import pytest

from cieea import db
from cieea.config import Config, GithubConfig, LLMConfig, PathsConfig, WebConfig
from cieea.research import github
from cieea.research.http import Fetcher
from cieea.schemas import RepoSummary
from fakes import FakeResponse, FakeSession

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "github"
API = "https://api.github.com"
NOW = dt.datetime(2026, 11, 27, tzinfo=dt.timezone.utc)
JOB_TERMS = ["Python", "FastAPI", "Postgres", "Kubernetes", "Docker", "React", "Terraform", "Go"]


@pytest.fixture
def cfg(tmp_path):
    return Config(
        llm=LLMConfig(), github=GithubConfig(token_env="CIEEA_TEST_GH_TOKEN"),
        web=WebConfig(user_agent="CIEEA-test/1.0", delay_s=0.0),
        paths=PathsConfig(db=tmp_path / "t.db", runs=tmp_path / "runs"), root=tmp_path,
    )


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.paths.db)
    db.migrate(c)
    yield c
    c.close()


def routes(*names: str) -> dict[str, FakeResponse]:
    """Load recorded GitHub responses: {api path: JSON body or raw text}."""
    out: dict[str, FakeResponse] = {}
    for name in names:
        recorded = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
        for path, body in recorded.items():
            text = body if isinstance(body, str) else json.dumps(body)
            out[API + path] = FakeResponse(200, text, {"Content-Type": "application/json",
                                                       "X-RateLimit-Remaining": "4000"})
    return out


@pytest.fixture
def gh(conn, cfg, monkeypatch):
    monkeypatch.delenv("CIEEA_TEST_GH_TOKEN", raising=False)
    session = FakeSession(routes("org", "fleet-api", "dashboard"))
    return Fetcher(conn, cfg, session=session, sleep=lambda s: None, clock=NOW.timestamp), session


def org_repos(fetcher) -> dict[str, RepoSummary]:
    return {r.name: r for r in github.list_repos(fetcher, "acmerobotics", now=NOW)}


# ---- find orgs -------------------------------------------------------------

def test_find_orgs_website_first_dedupe_no_autopick(gh):
    fetcher, _ = gh
    links = ["https://github.com/acmerobotics", "https://github.com/acme-labs/notebook",
             "https://github.com/about", "https://github.com/acmerobotics/fleet-api"]
    found = github.find_orgs(fetcher, "Acme Robotics", links)
    assert [(c.login, c.source) for c in found] == [
        ("acmerobotics", "website"), ("acme-labs", "website"), ("acme-fan-club", "search")]
    robotics, labs, fan = found
    assert robotics.description == "Warehouse robots" and robotics.public_repos == 5
    assert labs.type == "User" and labs.description == "Research experiments"  # /users fallback
    assert fan.type == "Organization" and fan.description is None


# ---- list repos ------------------------------------------------------------

def test_list_repos_filters(gh):
    fetcher, _ = gh
    repos = org_repos(fetcher)
    assert set(repos) == {"fleet-api", "dashboard", "legacy-sim"}  # fork and 2y-inactive dropped
    assert repos["legacy-sim"].archived and not repos["fleet-api"].archived
    assert repos["dashboard"].default_branch == "develop"
    assert repos["fleet-api"].topics == ["robotics", "fastapi", "postgresql"]


def test_list_repos_user_fallback(gh):
    fetcher, session = gh
    repos = github.list_repos(fetcher, "acme-labs", now=NOW)
    assert [r.full_name for r in repos] == ["acme-labs/notebook"]
    assert API + "/orgs/acme-labs/repos?type=public&sort=pushed&per_page=100&page=1" in session.urls()


# ---- prerank ---------------------------------------------------------------

def test_prerank_deterministic(gh):
    fetcher, _ = gh
    repos = list(org_repos(fetcher).values())
    ranked = github.prerank(repos, JOB_TERMS, now=NOW)
    assert [r.name for r, _ in ranked] == ["fleet-api", "dashboard", "legacy-sim"]
    scores = dict((r.name, s) for r, s in ranked)
    # fleet-api: 3 * {Python, FastAPI, PostgreSQL} + 2 (7 days) + log10(121)
    assert scores["fleet-api"] == pytest.approx(9 + 2 + 2.083, abs=1e-3)
    assert scores["dashboard"] == pytest.approx(3 + 1 + 1.663, abs=1e-3)  # React, 57 days
    assert github.prerank(list(reversed(repos)), JOB_TERMS, now=NOW) == ranked
    assert len(github.prerank(repos, JOB_TERMS, top_n=1, now=NOW)) == 1


def test_recency_bonus():
    assert github.recency_bonus("2026-11-01T00:00:00Z", NOW) == 2
    assert github.recency_bonus("2026-09-15T00:00:00Z", NOW) == 1
    assert github.recency_bonus("2026-02-01T00:00:00Z", NOW) == 0.5
    assert github.recency_bonus("2024-01-01T00:00:00Z", NOW) == 0
    assert github.recency_bonus(None, NOW) == 0


# ---- path classification ---------------------------------------------------

def test_classify_paths():
    paths = [
        "tests/test_a.py", "pkg/test_b.py", "svc/handler_test.go", "src/test/java/AppTest.java",
        "web/__tests__/x.js", "web/a.spec.ts", "web/b.test.js", "spec/user_spec.rb",
        "src/testing.py", "latest/notes.md",
        ".github/workflows/ci.yml", ".gitlab-ci.yml", ".circleci/config.yml", "Jenkinsfile",
        "azure-pipelines.yml", ".github/dependabot.yml",
        "Dockerfile", "api/Dockerfile.prod", "docker-compose.dev.yml", "charts/x/Chart.yaml",
        "helm/values.yaml", "k8s/svc.yaml", "infra/main.tf", "serverless.yml", "fly.toml",
        "vercel.json", "netlify.toml", "Procfile", "app.yaml", "cdk.json",
        "CONTRIBUTING.md", ".github/CODE_OF_CONDUCT.md", "src/CONTRIBUTING.md",
        "node_modules/x/tests/test_y.py", "node_modules/x/Dockerfile",
    ]
    out = github.classify_paths(paths)
    assert out["tests"] == paths[:8]
    assert out["ci"] == paths[10:15]
    assert out["deploy"] == paths[16:30]
    assert out["contribution"] == ["CONTRIBUTING.md", ".github/CODE_OF_CONDUCT.md"]
    assert not out["cla"]
    assert {"GitHub Actions", "GitLab CI", "CircleCI", "Jenkins", "Azure Pipelines", "Docker",
            "Helm", "Kubernetes", "Terraform", "Fly.io", "Vercel", "Netlify", "Heroku",
            "AWS CDK"} == out["techs"]
    assert github.classify_paths([".github/CLA.md"])["cla"]
    assert github.classify_paths(["individual-cla.md"])["cla"]
    assert not github.classify_paths(["src/clamp.py"])["cla"]


def test_select_manifests_root_first_and_capped():
    paths = ["docs/requirements.txt", "a/b/go.mod", "requirements.txt", "package.json",
             "node_modules/x/package.json", "pyproject.toml", "README.md"]
    assert github.select_manifests(paths) == [
        ("package.json", "npm"), ("pyproject.toml", "python"), ("requirements.txt", "python")]
    assert len(github.select_manifests(paths, limit=10)) == 5


def test_evidence_url():
    assert (github.evidence_url("acme/x", "feature/a b", "src/my file.py")
            == "https://github.com/acme/x/blob/feature/a%20b/src/my%20file.py")


# ---- dependency parsing ----------------------------------------------------

@pytest.mark.parametrize("path, text, expected", [
    ("package.json",
     '{"dependencies": {"react": "^18"}, "devDependencies": {"jest": "^29", "react": "^18"},'
     ' "peerDependencies": {"@nestjs/core": "^10"}}',
     ["react", "jest", "@nestjs/core"]),
    ("composer.json", '{"require": {"php": ">=8", "ext-json": "*", "laravel/framework": "^10"},'
                      ' "require-dev": {"phpunit/phpunit": "^10"}}',
     ["laravel/framework", "phpunit/phpunit"]),
    ("requirements-dev.txt", "# c\nDjango>=4.2  # web\n-r base.txt\n-e .\n\npsycopg2-binary==2.9\n",
     ["django", "psycopg2-binary"]),
    ("pyproject.toml",
     '[project]\ndependencies = ["flask>=3", "redis"]\n'
     '[project.optional-dependencies]\ntest = ["pytest"]\n'
     '[dependency-groups]\nlint = ["ruff", {include-group = "test"}]\n'
     '[tool.poetry.dependencies]\npython = "^3.11"\ncelery = "^5"\n'
     '[tool.poetry.group.dev.dependencies]\nmypy = "*"\n',
     ["flask", "redis", "pytest", "ruff", "celery", "mypy"]),
    ("go.mod",
     "module example.com/x\n\ngo 1.22\n\nrequire github.com/gin-gonic/gin v1.9.1\n"
     "require (\n\tgithub.com/lib/pq v1.10.9 // indirect\n\tgoogle.golang.org/grpc v1.60.0\n)\n",
     ["github.com/gin-gonic/gin", "github.com/lib/pq", "google.golang.org/grpc"]),
    ("pom.xml",
     '<project xmlns="http://maven.apache.org/POM/4.0.0"><dependencies>'
     "<dependency><groupId>org.springframework.boot</groupId>"
     "<artifactId>spring-boot-starter-web</artifactId></dependency>"
     "<dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId>"
     "<scope>test</scope></dependency></dependencies></project>",
     ["org.springframework.boot:spring-boot-starter-web", "org.junit.jupiter:junit-jupiter"]),
    ("app/build.gradle.kts",
     'dependencies {\n  implementation("io.ktor:ktor-server-core:2.3.0")\n'
     "  testImplementation 'org.junit.jupiter:junit-jupiter:5.10.0'\n}\n",
     ["io.ktor:ktor-server-core", "org.junit.jupiter:junit-jupiter"]),
    ("Cargo.toml", '[dependencies]\ntokio = "1"\nserde = { version = "1" }\n'
                   '[dev-dependencies]\ncriterion = "0.5"\n',
     ["tokio", "serde", "criterion"]),
    ("Gemfile", "source 'https://rubygems.org'\ngem 'rails', '~> 7.1'\n  gem \"rspec-rails\"\n",
     ["rails", "rspec-rails"]),
])
def test_parse_manifest(path, text, expected):
    assert github.parse_manifest(path, text) == expected


def test_parse_manifest_bad_input(caplog):
    with caplog.at_level(logging.WARNING, logger="cieea.research.github"):
        assert github.parse_manifest("package.json", "{not json") == []
        assert github.parse_manifest("pom.xml", "<project>") == []
        assert github.parse_manifest("setup.cfg", "[metadata]") == []
    assert "could not parse" in caplog.text and "no parser" in caplog.text


# ---- deep scan -------------------------------------------------------------

def test_scan_python_repo(gh):
    fetcher, session = gh
    ev = github.scan_repo(fetcher, "acmerobotics/fleet-api", JOB_TERMS, now=NOW)
    base = API + "/repos/acmerobotics/fleet-api"
    urls = session.urls()
    assert urls.count(base + "/git/trees/main?recursive=1") == 1
    assert [u for u in urls if "/contents/" in u] == [
        base + "/contents/pyproject.toml", base + "/contents/requirements-dev.txt",
        base + "/contents/requirements.txt"]  # <= 3, docs/requirements.txt skipped
    assert all(h["Accept"] == github.RAW for u, h in session.calls if "/contents/" in u)

    assert ev.url == "https://github.com/acmerobotics/fleet-api" and ev.default_branch == "main"
    assert ev.languages == {"Python": 120000, "Dockerfile": 800, "Shell": 300}
    assert [m.path for m in ev.manifests] == ["pyproject.toml", "requirements-dev.txt",
                                              "requirements.txt"]
    assert ev.manifests[0].url == "https://github.com/acmerobotics/fleet-api/blob/main/pyproject.toml"
    assert ev.dependencies == ["fastapi", "sqlalchemy", "psycopg", "pydantic", "pytest",
                               "pytest-cov", "httpx", "uvicorn", "boto3"]
    assert ev.test_frameworks == ["pytest"]
    assert {"FastAPI", "SQLAlchemy", "PostgreSQL", "Pydantic", "AWS", "GitHub Actions",
            "Docker", "Kubernetes", "Terraform"} <= set(ev.techs)

    assert ev.test_file_count == 4
    assert ev.test_files[2].url == ("https://github.com/acmerobotics/fleet-api/blob/main/"
                                    "tests/test_api.py")
    assert [f.path for f in ev.ci_files] == [".github/workflows/ci.yml",
                                             ".github/workflows/release.yaml"]
    assert [f.path for f in ev.deploy_files] == ["Dockerfile", "docker-compose.yml",
                                                 "deploy/k8s/deployment.yaml", "infra/main.tf"]
    assert [f.path for f in ev.contribution_files] == ["CONTRIBUTING.md", "CODE_OF_CONDUCT.md"]
    assert ev.has_cla and not ev.tree_truncated

    assert [c.sha for c in ev.recent_commits] == ["c3", "c2", "c1"]
    assert ev.recent_commits[0].message == "Add fleet status endpoint"
    assert ev.recent_commits[1].author == "Bob B"
    assert ev.commits_last_90d == 2
    assert [c.login for c in ev.contributors] == ["alice", "bob"]  # bots skipped
    assert [(i.number, i.labels) for i in ev.newcomer_issues] == [
        (12, ["good first issue", "help wanted"]), (15, ["help wanted", "docs"])]  # PR 13 skipped
    assert ev.releases[0].tag == "v1.2.0"
    assert ev.deployments[0].environment == "production"

    assert ev.matched_job_terms == ["Docker", "FastAPI", "Kubernetes", "PostgreSQL", "Python",
                                    "Terraform"]
    assert ev.relevance_score == pytest.approx(18 + 2 + 2.083, abs=1e-3)
    assert ev.scanned_at == NOW.isoformat()


def test_scan_node_repo_uses_summary(gh):
    fetcher, session = gh
    summary = org_repos(fetcher)["dashboard"]
    ev = github.scan_repo(fetcher, summary.full_name, JOB_TERMS, repo=summary, now=NOW)
    assert API + "/repos/acmerobotics/dashboard" not in session.urls()  # no metadata call
    assert [m.path for m in ev.manifests] == ["package.json", "packages/ui/package.json"]
    assert ev.manifests[0].ecosystem == "npm"
    assert ev.test_frameworks == ["Jest", "Playwright", "Testing Library", "Vitest"]
    assert {"React", "Redux", "Vite", "CircleCI", "Vercel"} <= set(ev.techs)
    assert ev.test_file_count == 3
    assert ev.test_files[0].url == ("https://github.com/acmerobotics/dashboard/blob/develop/"
                                    "src/__tests__/App.test.jsx")
    assert [f.path for f in ev.ci_files] == [".circleci/config.yml"]
    assert [f.path for f in ev.deploy_files] == ["vercel.json"]
    assert ev.tree_truncated and not ev.has_cla
    assert ev.commits_last_90d == 0 and ev.newcomer_issues == [] and ev.releases == []
    assert ev.matched_job_terms == ["React"]


def test_scan_missing_repo_raises(gh):
    fetcher, _ = gh
    with pytest.raises(LookupError):
        github.scan_repo(fetcher, "acmerobotics/nope", JOB_TERMS, now=NOW)


# ---- persistence and re-runs -----------------------------------------------

def test_scan_repos_saves_and_reruns_from_cache(conn, gh):
    fetcher, session = gh
    repos = [r for r, _ in github.prerank(org_repos(fetcher).values(), JOB_TERMS, top_n=2,
                                          now=NOW)]
    cid = conn.execute("INSERT INTO companies (name) VALUES ('Acme Robotics')").lastrowid
    results = github.scan_repos(conn, fetcher, repos, JOB_TERMS, company_id=cid, now=NOW)
    assert [e.full_name for e in results] == ["acmerobotics/fleet-api", "acmerobotics/dashboard"]
    assert github.load_evidence(conn, "acmerobotics/fleet-api") == results[0]
    assert github.load_evidence(conn, "acmerobotics/missing") is None

    calls = len(session.calls)
    again = github.scan_repos(conn, fetcher, repos, JOB_TERMS, now=NOW)
    assert len(session.calls) == calls  # every response served from the SQLite cache
    assert again == results
    rows = conn.execute("SELECT full_name, company_id FROM repos ORDER BY full_name").fetchall()
    assert [tuple(r) for r in rows] == [("acmerobotics/dashboard", cid),
                                        ("acmerobotics/fleet-api", cid)]  # company_id kept


def test_scan_repos_stops_when_rate_limit_low(conn, gh, caplog):
    fetcher, session = gh
    repos = list(org_repos(fetcher).values())
    fetcher.github_remaining = 10
    before = len(session.calls)
    with caplog.at_level(logging.WARNING, logger="cieea.research.github"):
        assert github.scan_repos(conn, fetcher, repos, JOB_TERMS, now=NOW) == []
    assert len(session.calls) == before and "rate limit" in caplog.text
