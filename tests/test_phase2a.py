"""Phase 2a tests: Fetcher, techdetect, website crawl, pasted social text. Offline only."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from cieea import db
from cieea.config import Config, GithubConfig, LLMConfig, PathsConfig, WebConfig
from cieea.research import social, techdetect, web
from cieea.research.http import Fetcher, PolicyError
from fakes import FakeResponse, FakeSession

SITE = Path(__file__).resolve().parent / "fixtures" / "site"
UA = "CIEEA-test/1.0 (tests)"
BASE = "https://www.acme.test"
HTML = {"content-type": "text/html; charset=utf-8"}
DAY = 24 * 3600


class Clock:
    """Fake time: ``sleep`` advances it and is recorded."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def cfg(tmp_path):
    return Config(
        llm=LLMConfig(), github=GithubConfig(token_env="CIEEA_TEST_GH_TOKEN"),
        web=WebConfig(user_agent=UA, delay_s=1.0),
        paths=PathsConfig(db=tmp_path / "t.db", runs=tmp_path / "runs"), root=tmp_path,
    )


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.paths.db)
    db.migrate(c)
    yield c
    c.close()


@pytest.fixture
def clock():
    return Clock()


def make(conn, cfg, clock, routes):
    session = FakeSession(routes)
    return Fetcher(conn, cfg, session=session, sleep=clock.sleep, clock=clock), session


def fixture(name: str) -> str:
    return (SITE / name).read_text(encoding="utf-8")


def site_routes() -> dict[str, FakeResponse]:
    pages = {"/": "home.html", "/about": "about.html", "/careers": "careers.html",
             "/privacy": "privacy.html", "/blog": "blog.html", "/private/admin": "private.html"}
    routes = {BASE + path: FakeResponse(200, fixture(name), HTML) for path, name in pages.items()}
    routes[BASE + "/robots.txt"] = FakeResponse(200, fixture("robots.txt"),
                                                {"content-type": "text/plain"})
    return routes


# ---- migration -------------------------------------------------------------

def test_migration_2_tables(conn):
    assert db.schema_version(conn) == len(db.MIGRATIONS)
    assert db.migrate(conn) == len(db.MIGRATIONS)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"http_cache", "companies", "repos"} <= tables


# ---- policy and robots -----------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://linkedin.com/company/acme", "https://www.linkedin.com/in/someone",
    "https://m.facebook.com/acme", "https://www.indeed.com/cmp/acme",
    "https://www.glassdoor.com/Overview", "https://instagram.com/acme",
])
def test_policy_blocklist(conn, cfg, clock, url):
    fetcher, session = make(conn, cfg, clock, {})
    with pytest.raises(PolicyError, match="paste|Copy"):
        fetcher.get_text(url)
    assert session.calls == []


def test_lookalike_domain_not_blocked(conn, cfg, clock):
    fetcher, _ = make(conn, cfg, clock, {"https://notlinkedin.com/": FakeResponse(200, "ok")})
    assert fetcher.get_text("https://notlinkedin.com/") == "ok"


def test_robots_disallowed_is_skipped(conn, cfg, clock):
    fetcher, session = make(conn, cfg, clock, site_routes())
    assert fetcher.get_text(BASE + "/private/admin") is None
    assert BASE + "/private/admin" not in session.urls()
    assert fetcher.get_text(BASE + "/about") is not None
    assert session.urls().count(BASE + "/robots.txt") == 1  # parsed once per host
    assert all(headers["User-Agent"] == UA for _, headers in session.calls)


def test_robots_forbidden_disallows_all(conn, cfg, clock):
    routes = {"https://shy.test/robots.txt": FakeResponse(403, "no"),
              "https://shy.test/": FakeResponse(200, "hi")}
    fetcher, session = make(conn, cfg, clock, routes)
    assert fetcher.get_text("https://shy.test/") is None
    assert "https://shy.test/" not in session.urls()


# ---- cache -----------------------------------------------------------------

def test_cache_ttl_and_conditional_requests(conn, cfg, clock):
    url = "https://cache.test/page"
    seen_headers: list[dict[str, str]] = []

    def route(u, headers):
        seen_headers.append(headers)
        if headers.get("If-None-Match") == '"v1"':
            return FakeResponse(304, "")
        return FakeResponse(200, "body v1", {"ETag": '"v1"', "Last-Modified": "Mon, 01 Jan 2024"})

    fetcher, session = make(conn, cfg, clock, {url: route})
    assert fetcher.get_text(url) == "body v1"
    assert fetcher.get(url).from_cache  # fresh: no network
    assert len(seen_headers) == 1

    clock.now += 6 * DAY
    assert fetcher.get(url).from_cache and len(seen_headers) == 1  # web TTL is 7 days

    clock.now += 2 * DAY
    assert fetcher.get_text(url) == "body v1"  # stale -> conditional -> 304
    assert seen_headers[-1]["If-None-Match"] == '"v1"'
    assert seen_headers[-1]["If-Modified-Since"] == "Mon, 01 Jan 2024"
    assert fetcher.get(url).from_cache and len(seen_headers) == 2  # 304 refreshed fetched_at


def test_errors_not_cached(conn, cfg, clock):
    fetcher, session = make(conn, cfg, clock, {})
    assert fetcher.get_text("https://x.test/missing") is None
    assert fetcher.get_text("https://x.test/missing") is None
    assert session.urls().count("https://x.test/missing") == 2
    assert conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0] == 0


def test_per_host_delay(conn, cfg, clock):
    routes = {f"https://slow.test/{i}": FakeResponse(200, str(i)) for i in range(3)}
    fetcher, _ = make(conn, cfg, clock, routes)
    for i in range(3):
        fetcher.get_text(f"https://slow.test/{i}")
    # robots.txt, /0, /1, /2 back to back on one host -> 3 waits of delay_s
    assert clock.sleeps == [1.0, 1.0, 1.0]
    fetcher.get_text("https://slow.test/0")  # cache hit: no wait
    assert len(clock.sleeps) == 3


# ---- GitHub ----------------------------------------------------------------

def test_github_headers_ttl_and_rate_limit(conn, cfg, clock, monkeypatch, caplog):
    monkeypatch.setenv("CIEEA_TEST_GH_TOKEN", "tok123")
    url = "https://api.github.com/orgs/acme"
    body = json.dumps({"login": "acme", "public_repos": 3})
    fetcher, session = make(conn, cfg, clock, {
        url: FakeResponse(200, body, {"X-RateLimit-Remaining": "10",
                                      "Content-Type": "application/json"})})
    with caplog.at_level(logging.WARNING, logger="cieea.research.http"):
        assert fetcher.get_json(url) == {"login": "acme", "public_repos": 3}
    assert session.urls() == [url]  # no robots.txt for the API
    sent = session.calls[0][1]
    assert sent["Authorization"] == "Bearer tok123"
    assert sent["X-GitHub-Api-Version"] == "2022-11-28"
    assert sent["Accept"] == "application/vnd.github+json"
    assert fetcher.github_remaining == 10 and fetcher.github_low
    assert "rate limit" in caplog.text

    clock.now += DAY + 1  # GitHub TTL is 1 day
    fetcher.get_json(url)
    assert session.urls() == [url, url]


def test_github_without_token_and_raw_accept(conn, cfg, clock, monkeypatch):
    monkeypatch.delenv("CIEEA_TEST_GH_TOKEN", raising=False)
    url = "https://api.github.com/repos/acme/x/contents/package.json"
    fetcher, session = make(conn, cfg, clock, {url: FakeResponse(200, "{}")})
    fetcher.get_text(url, accept="application/vnd.github.raw")
    sent = session.calls[0][1]
    assert "Authorization" not in sent and sent["Accept"] == "application/vnd.github.raw"
    assert not fetcher.github_low


# ---- techdetect ------------------------------------------------------------

def test_detect():
    text = ("We run Postgres on k8s, ship a Next.js frontend, write C++ and C#, "
            "and build Go services with Node.js. Python/Django too.")
    found = techdetect.detect(text)
    assert {"PostgreSQL", "Kubernetes", "Next.js", "C++", "C#", "Go", "Node.js",
            "Python", "Django"} <= found
    assert "JavaScript" not in found  # 'js' inside next.js / node.js
    assert "Java" not in techdetect.detect("JavaScript only")
    assert "SQL" not in techdetect.detect("PostgreSQL and NoSQL")


def test_detect_avoids_english_words():
    text = "We go to market fast, rest when needed, and rust never sleeps in spring."
    assert techdetect.detect(text) == set()
    assert techdetect.detect("A REST API in Rust") == {"REST", "Rust"}
    assert techdetect.detect("ruby on rails, Rails, apache spark") == {
        "Ruby", "Ruby on Rails", "Apache Spark"}


def test_normalize():
    assert techdetect.normalize("postgres") == "PostgreSQL"
    assert techdetect.normalize(" K8S ") == "Kubernetes"
    assert techdetect.normalize("nextjs") == "Next.js"
    assert techdetect.normalize("golang") == "Go"
    assert techdetect.normalize("go") == "Go"
    assert techdetect.normalize("Some Unknown Tool ") == "Some Unknown Tool"


def test_from_packages():
    names = ["react", "react-dom@18.2.0", "boto3>=1.28", "pytest", "@nestjs/core",
             "jest-environment-jsdom", "org.springframework.boot:spring-boot-starter-web",
             "psycopg2-binary==2.9", "leftpad"]
    assert techdetect.from_packages(names) == {
        "React", "AWS", "pytest", "NestJS", "Jest", "Spring Boot", "PostgreSQL"}


def test_taxonomy_shape():
    assert len(techdetect.TAXONOMY) >= 140
    seen: dict[str, str] = {}
    for canonical, aliases in techdetect.TAXONOMY.items():
        terms = list(aliases) + list(techdetect.EXACT_CASE.get(canonical, []))
        if canonical not in techdetect.EXACT_CASE.get(canonical, []):
            terms.append(canonical)
        for term in terms:
            key = term.lower()
            assert seen.setdefault(key, canonical) == canonical, f"{term} is ambiguous"
    assert set(techdetect.EXACT_CASE) <= set(techdetect.TAXONOMY)
    assert set(techdetect.PACKAGE_MAP.values()) <= set(techdetect.TAXONOMY)


# ---- web crawl -------------------------------------------------------------

def test_crawl_company(conn, cfg, clock):
    fetcher, session = make(conn, cfg, clock, site_routes())
    pages = web.crawl_company(fetcher, "www.acme.test")
    urls = [p.url for p in pages]
    assert urls[0] == BASE + "/"
    # about (0) < careers (5) < blog (8) < jobs/backend (6, discovered later) ... privacy last
    assert urls.index(BASE + "/about") < urls.index(BASE + "/careers") < urls.index(BASE + "/blog")
    assert urls[-1] == BASE + "/privacy"
    assert all(u.startswith(BASE) for u in session.urls() if "acme.test" in u)
    assert not any("other.test" in u or "linkedin" in u or u.endswith(".png")
                   for u in session.urls())
    assert BASE + "/private/admin" not in session.urls()

    home = pages[0]
    assert home.title == "Acme Robotics - Warehouse robots"
    assert "NAVIGATION-ONLY-TEXT" not in home.text and "FOOTER-ONLY-TEXT" not in home.text
    assert "var tracking" not in home.text
    assert home.github_links == ["https://github.com/acmerobotics"]
    assert set(home.techs) == {"Kubernetes", "gRPC"}  # "go to market" is not Go

    about = next(p for p in pages if p.url == BASE + "/about")
    assert {"Python", "PostgreSQL", "Go", "AWS"} <= set(about.techs)
    assert about.github_links == ["https://github.com/acme-labs"]
    blog = next(p for p in pages if p.url == BASE + "/blog")
    assert len(blog.text) == web.MAX_PAGE_CHARS and "Redis" in blog.techs
    assert ("Kubernetes", BASE + "/") in web.tech_evidence(pages)


def test_crawl_max_pages_and_cache(conn, cfg, clock):
    fetcher, session = make(conn, cfg, clock, site_routes())
    assert len(web.crawl_company(fetcher, BASE, max_pages=2)) == 2
    first = len(session.calls)
    web.crawl_company(fetcher, BASE, max_pages=2)
    assert len(session.calls) == first  # second run served from the SQLite cache


# ---- pasted social text ----------------------------------------------------

def test_load_pasted(tmp_path):
    folder = tmp_path / "acme-robotics"
    folder.mkdir()
    (folder / "notes.txt").write_text("my   notes\n\n\n\nmore", encoding="utf-8")
    (folder / "linkedin.txt").write_text("About Acme\t\tRobots", encoding="utf-8")
    (folder / "extra.txt").write_text("extra", encoding="utf-8")
    text = social.load_pasted("acme-robotics", base=tmp_path)
    assert text == ("## linkedin.txt\nAbout Acme Robots\n\n## notes.txt\nmy notes\n\nmore"
                    "\n\n## extra.txt\nextra")


def test_load_pasted_cap_missing_and_bad_slug(tmp_path):
    folder = tmp_path / "big"
    folder.mkdir()
    (folder / "facebook.txt").write_text("x" * 20000, encoding="utf-8")
    assert len(social.load_pasted("big", base=tmp_path)) == social.MAX_CHARS
    assert social.load_pasted("nobody", base=tmp_path) == ""
    for bad in ("../etc", "Acme", "a/b", ""):
        with pytest.raises(ValueError):
            social.load_pasted(bad, base=tmp_path)
