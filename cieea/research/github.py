"""GitHub evidence scanner: find orgs, list and pre-rank repos, deep-scan them. 0 LLM tokens.

Every request goes through the cached Fetcher. Every file claim carries a
https://github.com/{repo}/blob/{branch}/{path} URL so it links to real code.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import re
import sqlite3
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote, urlencode

from cieea.research import techdetect
from cieea.research.http import Fetcher
from cieea.research.web import github_org
from cieea.schemas import (
    Commit, Contributor, Deployment, EvidenceFile, Manifest, NewcomerIssue, OrgCandidate,
    Release, RepoEvidence, RepoSummary,
)

log = logging.getLogger(__name__)

API = "https://api.github.com"
RAW = "application/vnd.github.raw"
INACTIVE_DAYS = 2 * 365
MAX_REPO_PAGES = 3
MAX_MANIFESTS = 3
MAX_FILES_PER_KIND = 25
README_CHARS = 2000
NEWCOMER_LABELS = ("good first issue", "help wanted")
TEST_FRAMEWORKS = frozenset({
    "pytest", "unittest", "Jest", "Vitest", "Mocha", "JUnit", "TestNG", "RSpec", "Cypress",
    "Playwright", "Selenium", "Puppeteer", "Testing Library",
})
_LOGIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
_VENDORED = re.compile(r"(^|/)(node_modules|vendor|third_party|\.venv|venv)/")

# ---- path patterns ---------------------------------------------------------

TEST_PATTERNS = [re.compile(p) for p in (
    r"(^|/)(tests?|__tests__)/",
    r"(^|/)src/test/java/",
    r"(^|/)test_[^/]*\.py$",
    r"_test\.(py|go)$",
    r"\.(spec|test)\.[cm]?[jt]sx?$",
    r"_spec\.rb$",
)]

# (pattern, tech or None)
CI_PATTERNS: list[tuple[re.Pattern[str], str | None]] = [
    (re.compile(r"^\.github/workflows/[^/]+\.ya?ml$"), "GitHub Actions"),
    (re.compile(r"^\.gitlab-ci\.ya?ml$"), "GitLab CI"),
    (re.compile(r"^\.circleci/config\.ya?ml$"), "CircleCI"),
    (re.compile(r"(^|/)Jenkinsfile$"), "Jenkins"),
    (re.compile(r"^azure-pipelines\.ya?ml$"), "Azure Pipelines"),
]

DEPLOY_PATTERNS: list[tuple[re.Pattern[str], str | None]] = [
    (re.compile(r"(^|/)Dockerfile([.-][^/]*)?$"), "Docker"),
    (re.compile(r"(^|/)docker-compose[^/]*\.ya?ml$"), "Docker"),
    (re.compile(r"(^|/)helm/"), "Helm"),
    (re.compile(r"(^|/)Chart\.yaml$"), "Helm"),
    (re.compile(r"(^|/)k8s/"), "Kubernetes"),
    (re.compile(r"\.tf$"), "Terraform"),
    (re.compile(r"(^|/)serverless\.ya?ml$"), None),
    (re.compile(r"(^|/)fly\.toml$"), "Fly.io"),
    (re.compile(r"(^|/)vercel\.json$"), "Vercel"),
    (re.compile(r"(^|/)netlify\.toml$"), "Netlify"),
    (re.compile(r"(^|/)Procfile$"), "Heroku"),
    (re.compile(r"(^|/)app\.ya?ml$"), None),
    (re.compile(r"(^|/)cdk\.json$"), "AWS CDK"),
]

CONTRIB_PATTERN = re.compile(
    r"^(\.github/|docs/)?(CONTRIBUTING|CODE_OF_CONDUCT)(\.(md|rst|txt))?$", re.IGNORECASE)
CLA_PATTERN = re.compile(r"(^|/)(\.clabot|cla(\.[a-z]+)?|[a-z-]*-cla(\.[a-z]+)?)$", re.IGNORECASE)

# (file-name pattern, ecosystem) in fetch-priority order.
MANIFEST_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(^|/)package\.json$"), "npm"),
    (re.compile(r"(^|/)pyproject\.toml$"), "python"),
    (re.compile(r"(^|/)requirements[^/]*\.txt$"), "python"),
    (re.compile(r"(^|/)go\.mod$"), "go"),
    (re.compile(r"(^|/)pom\.xml$"), "maven"),
    (re.compile(r"(^|/)build\.gradle(\.kts)?$"), "gradle"),
    (re.compile(r"(^|/)Cargo\.toml$"), "cargo"),
    (re.compile(r"(^|/)Gemfile$"), "ruby"),
    (re.compile(r"(^|/)composer\.json$"), "composer"),
]


# ---- small helpers ---------------------------------------------------------


def _url(path: str, **params: Any) -> str:
    """Build an API URL with a stable query string (spaces as %20, ':' kept)."""
    url = API + path
    if params:
        url += "?" + urlencode(params, quote_via=quote, safe=":")
    return url


def _now(now: dt.datetime | None) -> dt.datetime:
    return now or dt.datetime.now(dt.timezone.utc)


def _parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def evidence_url(full_name: str, branch: str, path: str) -> str:
    """Return the github.com blob URL for ``path`` on ``branch`` of ``full_name``."""
    return f"https://github.com/{full_name}/blob/{quote(branch, safe='/')}/{quote(path, safe='/')}"


def recency_bonus(pushed_at: str | None, now: dt.datetime | None = None) -> float:
    """2 if pushed within 30 days, 1 within 90, 0.5 within 365, else 0."""
    pushed = _parse_time(pushed_at)
    if pushed is None:
        return 0.0
    days = (_now(now) - pushed).days
    if days <= 30:
        return 2.0
    if days <= 90:
        return 1.0
    if days <= 365:
        return 0.5
    return 0.0


def _score(overlap: int, pushed_at: str | None, stars: int, now: dt.datetime | None) -> float:
    return round(3 * overlap + recency_bonus(pushed_at, now) + math.log10(max(stars, 0) + 1), 3)


def _norm_terms(terms: Iterable[str]) -> dict[str, str]:
    """Map lowercase canonical job term -> canonical spelling."""
    out: dict[str, str] = {}
    for term in terms:
        canonical = techdetect.normalize(term)
        if canonical:
            out.setdefault(canonical.lower(), canonical)
    return out


def _lower_set(items: Iterable[str]) -> set[str]:
    return {techdetect.normalize(i).lower() for i in items if i and i.strip()}


# ---- 1. find orgs ----------------------------------------------------------


def _candidate(fetcher: Fetcher, login: str, source: str,
               hint: dict[str, Any] | None = None) -> OrgCandidate:
    data = (fetcher.get_json(_url(f"/orgs/{login}"))
            or fetcher.get_json(_url(f"/users/{login}")) or {})
    if not isinstance(data, dict):
        data = {}
    hint = hint or {}
    return OrgCandidate(
        login=data.get("login") or login,
        source=source,  # type: ignore[arg-type]
        type=data.get("type") or hint.get("type"),
        name=data.get("name"),
        description=data.get("description") or data.get("bio"),
        public_repos=data.get("public_repos"),
        html_url=data.get("html_url") or hint.get("html_url") or f"https://github.com/{login}",
    )


def find_orgs(fetcher: Fetcher, company: str, website_links: Iterable[str]) -> list[OrgCandidate]:
    """Return GitHub org/user candidates for ``company``; never picks one.

    Orgs linked from the company website come first, then the top 5 org search
    results. Duplicates (case-insensitive) are removed. The user confirms with --org.
    """
    seen: set[str] = set()
    candidates: list[OrgCandidate] = []
    for link in website_links:
        login = github_org(link) if "github.com" in link else link.strip()
        if not login or not _LOGIN.match(login) or login.lower() in seen:
            continue
        seen.add(login.lower())
        candidates.append(_candidate(fetcher, login, "website"))
    found = fetcher.get_json(_url("/search/users", q=f"{company} type:org", per_page=5)) or {}
    items = found.get("items") if isinstance(found, dict) else None
    for item in _as_list(items)[:5]:
        login = item.get("login") if isinstance(item, dict) else None
        if not login or login.lower() in seen:
            continue
        seen.add(login.lower())
        candidates.append(_candidate(fetcher, login, "search", item))
    return candidates


# ---- 2. list repos ---------------------------------------------------------


def _summary(item: dict[str, Any]) -> RepoSummary:
    return RepoSummary(
        full_name=item["full_name"],
        name=item.get("name") or item["full_name"].split("/")[-1],
        description=item.get("description"),
        topics=list(item.get("topics") or []),
        language=item.get("language"),
        stars=int(item.get("stargazers_count") or 0),
        pushed_at=item.get("pushed_at"),
        archived=bool(item.get("archived")),
        default_branch=item.get("default_branch") or "main",
        html_url=item.get("html_url") or f"https://github.com/{item['full_name']}",
    )


def list_repos(fetcher: Fetcher, org: str, now: dt.datetime | None = None) -> list[RepoSummary]:
    """List public repos of ``org`` (or a user account), most recently pushed first.

    Forks are dropped, archived repos are kept but flagged, and repos not pushed
    in two years are dropped.
    """
    cutoff = _now(now) - dt.timedelta(days=INACTIVE_DAYS)
    base, params = f"/orgs/{org}/repos", {"type": "public"}
    repos: list[RepoSummary] = []
    for page in range(1, MAX_REPO_PAGES + 1):
        items = fetcher.get_json(_url(base, **params, sort="pushed", per_page=100, page=page))
        if items is None and page == 1 and base.startswith("/orgs/"):
            base, params = f"/users/{org}/repos", {"type": "owner"}
            items = fetcher.get_json(_url(base, **params, sort="pushed", per_page=100, page=page))
        items = _as_list(items)
        reached_cutoff = False
        for item in items:
            if not isinstance(item, dict) or item.get("fork"):
                continue
            pushed = _parse_time(item.get("pushed_at"))
            if pushed is not None and pushed < cutoff:
                reached_cutoff = True
                continue
            repos.append(_summary(item))
        if len(items) < 100 or reached_cutoff:
            break
    return repos


# ---- 3. pre-rank -----------------------------------------------------------


def job_term_overlap(repo: RepoSummary, job_terms: Iterable[str]) -> set[str]:
    """Return canonical job terms visible in the repo name, description, topics or language."""
    wanted = _norm_terms(job_terms)
    text = f"{repo.name.replace('-', ' ').replace('_', ' ')} {repo.description or ''}"
    seen = {t.lower() for t in techdetect.detect(text)}
    seen |= _lower_set(repo.topics)
    if repo.language:
        seen |= _lower_set([repo.language])
    return {wanted[k] for k in wanted.keys() & seen}


def prerank(repos: Iterable[RepoSummary], job_terms: Iterable[str], top_n: int = 15,
            now: dt.datetime | None = None) -> list[tuple[RepoSummary, float]]:
    """Score repos deterministically and return the top ``top_n`` (best first).

    score = 3 * job_term_overlap + recency_bonus + log10(stars + 1).
    """
    terms = list(job_terms)
    scored = [(r, _score(len(job_term_overlap(r, terms)), r.pushed_at, r.stars, now))
              for r in repos]
    scored.sort(key=lambda pair: (-pair[1], -pair[0].stars, pair[0].full_name))
    return scored[:top_n]


# ---- 4. path classification ------------------------------------------------


def _first_tech(path: str, patterns: list[tuple[re.Pattern[str], str | None]]
                ) -> tuple[bool, str | None]:
    for pattern, tech in patterns:
        if pattern.search(path):
            return True, tech
    return False, None


def classify_paths(paths: Iterable[str]) -> dict[str, Any]:
    """Sort file paths into tests, ci, deploy and contribution files; detect a CLA.

    Returns ``{"tests": [...], "ci": [...], "deploy": [...], "contribution": [...],
    "cla": bool, "techs": set[str]}``. Vendored paths (node_modules, vendor, ...) are ignored.
    """
    out: dict[str, Any] = {"tests": [], "ci": [], "deploy": [], "contribution": [],
                           "cla": False, "techs": set()}
    for path in paths:
        if _VENDORED.search(path):
            continue
        if any(p.search(path) for p in TEST_PATTERNS):
            out["tests"].append(path)
        for kind, patterns in (("ci", CI_PATTERNS), ("deploy", DEPLOY_PATTERNS)):
            hit, tech = _first_tech(path, patterns)
            if hit:
                out[kind].append(path)
                if tech:
                    out["techs"].add(tech)
        if CONTRIB_PATTERN.match(path):
            out["contribution"].append(path)
        if CLA_PATTERN.search(path):
            out["cla"] = True
    return out


def select_manifests(paths: Iterable[str], limit: int = MAX_MANIFESTS) -> list[tuple[str, str]]:
    """Pick up to ``limit`` (path, ecosystem) manifests: root first, then shallowest."""
    found: list[tuple[int, int, str, str]] = []
    for path in paths:
        if _VENDORED.search(path):
            continue
        for index, (pattern, ecosystem) in enumerate(MANIFEST_PATTERNS):
            if pattern.search(path):
                found.append((path.count("/"), index, path, ecosystem))
                break
    found.sort()
    return [(path, eco) for _, _, path, eco in found[:limit]]


# ---- 5. dependency parsing -------------------------------------------------

_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_GO_REQ = re.compile(r"^\s*([^\s()]+)\s+v\S+")
_GRADLE_DEP = re.compile(
    r"""\b(?:implementation|api|compileOnly|runtimeOnly|testImplementation|testRuntimeOnly|"""
    r"""testCompileOnly|androidTestImplementation|kapt|ksp|annotationProcessor|classpath)"""
    r"""\s*\(?\s*['"]([^'":\s]+):([^'":\s]+)""")
_GEM = re.compile(r"""^\s*gem\s+['"]([^'"]+)['"]""", re.MULTILINE)


def _req_names(lines: Iterable[str]) -> list[str]:
    names: list[str] = []
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = _REQ_NAME.match(line)
        if match:
            names.append(match.group(1).lower())
    return names


def _parse_package_json(text: str) -> list[str]:
    data = json.loads(text)
    keys = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
    return [name for key in keys for name in (data.get(key) or {})]


def _parse_composer(text: str) -> list[str]:
    data = json.loads(text)
    names = [n for key in ("require", "require-dev") for n in (data.get(key) or {})]
    return [n for n in names if n != "php" and not n.startswith("ext-")]


def _parse_pyproject(text: str) -> list[str]:
    data = tomllib.loads(text)
    project = data.get("project") or {}
    specs: list[str] = list(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        specs += group
    for group in (data.get("dependency-groups") or {}).values():
        specs += [s for s in group if isinstance(s, str)]
    names = _req_names(specs)
    poetry = (data.get("tool") or {}).get("poetry") or {}
    tables = [poetry.get("dependencies") or {}, poetry.get("dev-dependencies") or {}]
    tables += [(g or {}).get("dependencies") or {} for g in (poetry.get("group") or {}).values()]
    names += [n.lower() for table in tables for n in table if n.lower() != "python"]
    return names


def _parse_go_mod(text: str) -> list[str]:
    names: list[str] = []
    in_block = False
    for raw in text.splitlines():
        line = raw.split("//", 1)[0].strip()
        if line.startswith("require ("):
            in_block = True
        elif in_block and line == ")":
            in_block = False
        elif in_block or line.startswith("require "):
            match = _GO_REQ.match(line.removeprefix("require ").strip())
            if match:
                names.append(match.group(1))
    return names


def _parse_pom(text: str) -> list[str]:
    root = ET.fromstring(text)
    names: list[str] = []
    for el in root.iter():
        if not isinstance(el.tag, str) or el.tag.rsplit("}", 1)[-1] != "dependency":
            continue
        fields = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip()
                  for child in el if isinstance(child.tag, str)}
        if fields.get("groupId") and fields.get("artifactId"):
            names.append(f"{fields['groupId']}:{fields['artifactId']}")
    return names


def _parse_gradle(text: str) -> list[str]:
    return [f"{g}:{a}" for g, a in _GRADLE_DEP.findall(text)]


def _parse_cargo(text: str) -> list[str]:
    data = tomllib.loads(text)
    keys = ("dependencies", "dev-dependencies", "build-dependencies")
    return [name for key in keys for name in (data.get(key) or {})]


def _parse_gemfile(text: str) -> list[str]:
    return _GEM.findall(text)


_PARSERS = {
    "package.json": _parse_package_json,
    "composer.json": _parse_composer,
    "pyproject.toml": _parse_pyproject,
    "go.mod": _parse_go_mod,
    "pom.xml": _parse_pom,
    "Cargo.toml": _parse_cargo,
    "Gemfile": _parse_gemfile,
}


def parse_manifest(path: str, text: str) -> list[str]:
    """Return dependency names declared in the manifest at ``path`` (deduped, in order).

    Unknown or malformed manifests log a warning and return [].
    """
    name = path.rsplit("/", 1)[-1]
    parser = _PARSERS.get(name)
    if parser is None and re.fullmatch(r"requirements[^/]*\.txt", name):
        parser = lambda t: _req_names(t.splitlines())  # noqa: E731
    if parser is None and re.fullmatch(r"build\.gradle(\.kts)?", name):
        parser = _parse_gradle
    if parser is None:
        log.warning("no parser for manifest %s", path)
        return []
    try:
        names = parser(text)
    except (ValueError, ET.ParseError, AttributeError, TypeError) as exc:
        log.warning("could not parse %s: %s", path, exc)
        return []
    return list(dict.fromkeys(names))


# ---- 6. deep scan ----------------------------------------------------------


def _commits(items: Any) -> list[Commit]:
    out: list[Commit] = []
    for item in _as_list(items):
        if not isinstance(item, dict) or "sha" not in item:
            continue
        commit = item.get("commit") or {}
        author = (item.get("author") or {}).get("login") or (commit.get("author") or {}).get("name")
        out.append(Commit(sha=item["sha"], date=(commit.get("author") or {}).get("date"),
                          author=author,
                          message=(commit.get("message") or "").split("\n", 1)[0].strip()))
    return out


def _contributors(items: Any) -> list[Contributor]:
    return [Contributor(login=c["login"], contributions=int(c.get("contributions") or 0),
                        profile_url=c.get("html_url") or f"https://github.com/{c['login']}")
            for c in _as_list(items)
            if isinstance(c, dict) and c.get("login")
            and c.get("type") != "Bot" and not c["login"].endswith("[bot]")]


def _newcomer_issues(fetcher: Fetcher, full_name: str) -> list[NewcomerIssue]:
    issues: dict[int, NewcomerIssue] = {}
    for label in NEWCOMER_LABELS:
        items = fetcher.get_json(_url(f"/repos/{full_name}/issues", state="open", labels=label))
        for item in _as_list(items):
            if not isinstance(item, dict) or "pull_request" in item or "number" not in item:
                continue
            issues.setdefault(item["number"], NewcomerIssue(
                number=item["number"], title=item.get("title") or "",
                url=item.get("html_url") or "",
                labels=[lb.get("name", "") for lb in item.get("labels") or []
                        if isinstance(lb, dict)]))
    return list(issues.values())


def _releases(items: Any) -> list[Release]:
    return [Release(tag=r.get("tag_name") or "", name=r.get("name"),
                    published_at=r.get("published_at"), url=r.get("html_url"))
            for r in _as_list(items) if isinstance(r, dict)]


def _deployments(items: Any) -> list[Deployment]:
    return [Deployment(environment=d.get("environment"), created_at=d.get("created_at"))
            for d in _as_list(items) if isinstance(d, dict)]


def _tree(fetcher: Fetcher, full_name: str, branch: str) -> tuple[list[str], bool]:
    data = fetcher.get_json(_url(f"/repos/{full_name}/git/trees/{quote(branch, safe='')}",
                                 recursive=1))
    if not isinstance(data, dict):
        log.warning("%s: no file tree", full_name)
        return [], False
    truncated = bool(data.get("truncated"))
    if truncated:
        log.warning("%s: file tree truncated by GitHub; evidence may be incomplete", full_name)
    paths = [e["path"] for e in _as_list(data.get("tree"))
             if isinstance(e, dict) and e.get("type") == "blob" and e.get("path")]
    return paths, truncated


def _manifests(fetcher: Fetcher, full_name: str, branch: str,
               paths: list[str]) -> list[Manifest]:
    manifests: list[Manifest] = []
    for path, ecosystem in select_manifests(paths):
        text = fetcher.get_text(_url(f"/repos/{full_name}/contents/{quote(path)}"), accept=RAW)
        if text is None:
            continue
        manifests.append(Manifest(path=path, ecosystem=ecosystem,
                                  url=evidence_url(full_name, branch, path),
                                  dependencies=parse_manifest(path, text)))
    return manifests


def _files(full_name: str, branch: str, paths: list[str]) -> list[EvidenceFile]:
    return [EvidenceFile(path=p, url=evidence_url(full_name, branch, p))
            for p in paths[:MAX_FILES_PER_KIND]]


def match_job_terms(job_terms: Iterable[str], techs: Iterable[str], languages: Iterable[str],
                    topics: Iterable[str], readme: str = "") -> list[str]:
    """Return canonical job terms found in techs, languages, topics or the README start."""
    wanted = _norm_terms(job_terms)
    seen = _lower_set(techs) | _lower_set(languages) | _lower_set(topics)
    seen |= {t.lower() for t in techdetect.detect(readme[:README_CHARS])}
    return sorted(wanted[k] for k in wanted.keys() & seen)


def scan_repo(fetcher: Fetcher, full_name: str, job_terms: Iterable[str],
              repo: RepoSummary | None = None,
              now: dt.datetime | None = None) -> RepoEvidence:
    """Deep-scan one repo into RepoEvidence (about 12 cached API calls, one tree call).

    Pass the RepoSummary from ``list_repos`` to skip the repo metadata call.
    """
    now = _now(now)
    if repo is None:
        meta = fetcher.get_json(_url(f"/repos/{full_name}"))
        if not isinstance(meta, dict) or "full_name" not in meta:
            raise LookupError(f"repo {full_name} not found")
        repo = _summary(meta)
    branch = repo.default_branch
    api = f"/repos/{full_name}"

    languages = fetcher.get_json(_url(f"{api}/languages"))
    languages = {k: int(v) for k, v in languages.items()} if isinstance(languages, dict) else {}
    paths, truncated = _tree(fetcher, full_name, branch)
    kinds = classify_paths(paths)
    manifests = _manifests(fetcher, full_name, branch, paths)
    readme = fetcher.get_text(_url(f"{api}/readme"), accept=RAW) or ""
    since = (now - dt.timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = _commits(fetcher.get_json(_url(f"{api}/commits", per_page=30)))
    last_90d = _commits(fetcher.get_json(_url(f"{api}/commits", since=since, per_page=100)))

    dependencies = list(dict.fromkeys(d for m in manifests for d in m.dependencies))
    package_techs = techdetect.from_packages(dependencies)
    techs = sorted(package_techs | kinds["techs"])
    matched = match_job_terms(job_terms, techs, languages, repo.topics, readme)
    return RepoEvidence(
        full_name=full_name, url=repo.html_url, description=repo.description,
        default_branch=branch, topics=repo.topics, stars=repo.stars, archived=repo.archived,
        pushed_at=repo.pushed_at, languages=languages, manifests=manifests,
        dependencies=dependencies, techs=techs,
        test_files=_files(full_name, branch, kinds["tests"]),
        test_file_count=len(kinds["tests"]),
        test_frameworks=sorted(package_techs & TEST_FRAMEWORKS),
        ci_files=_files(full_name, branch, kinds["ci"]),
        deploy_files=_files(full_name, branch, kinds["deploy"]),
        contribution_files=_files(full_name, branch, kinds["contribution"]),
        has_cla=kinds["cla"],
        recent_commits=recent, commits_last_90d=len(last_90d),
        contributors=_contributors(fetcher.get_json(_url(f"{api}/contributors", per_page=10))),
        newcomer_issues=_newcomer_issues(fetcher, full_name),
        releases=_releases(fetcher.get_json(_url(f"{api}/releases", per_page=10))),
        deployments=_deployments(fetcher.get_json(_url(f"{api}/deployments", per_page=10))),
        matched_job_terms=matched,
        relevance_score=_score(len(matched), repo.pushed_at, repo.stars, now),
        tree_truncated=truncated, scanned_at=now.isoformat(),
    )


# ---- 7. persistence --------------------------------------------------------


def save_evidence(conn: sqlite3.Connection, evidence: RepoEvidence,
                  company_id: int | None = None) -> None:
    """Upsert ``evidence`` into the repos table (an existing company_id is kept if None)."""
    with conn:
        conn.execute(
            """INSERT INTO repos (full_name, company_id, evidence, scanned_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(full_name) DO UPDATE SET
                 company_id = COALESCE(excluded.company_id, company_id),
                 evidence = excluded.evidence, scanned_at = excluded.scanned_at""",
            (evidence.full_name, company_id, evidence.model_dump_json(), evidence.scanned_at),
        )


def load_evidence(conn: sqlite3.Connection, full_name: str) -> RepoEvidence | None:
    """Return the stored RepoEvidence for ``full_name``, or None."""
    row = conn.execute("SELECT evidence FROM repos WHERE full_name = ?", (full_name,)).fetchone()
    return RepoEvidence.model_validate_json(row[0]) if row else None


def scan_repos(conn: sqlite3.Connection, fetcher: Fetcher, repos: Iterable[RepoSummary],
               job_terms: Iterable[str], company_id: int | None = None,
               now: dt.datetime | None = None) -> list[RepoEvidence]:
    """Deep-scan and save each repo; stop early when the GitHub rate limit runs low."""
    terms = list(job_terms)
    results: list[RepoEvidence] = []
    for repo in repos:
        if fetcher.github_low:
            log.warning("GitHub rate limit low; stopping deep scans before %s", repo.full_name)
            break
        evidence = scan_repo(fetcher, repo.full_name, terms, repo=repo, now=now)
        save_evidence(conn, evidence, company_id)
        results.append(evidence)
    return results
