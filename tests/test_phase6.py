"""Phase 6 tests: search URLs, company matching, targets, notes, contacts, due dates. Offline."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from cieea import cli, db, networking
from cieea.config import (
    Config, GithubConfig, LLMConfig, NetworkingConfig, PathsConfig, WebConfig,
)
from cieea.research.http import Fetcher, PolicyError
from cieea.schemas import (
    CompanyProfile, ContactList, ContactTarget, Contributor, ResearchReport, RepoEvidence,
)
from fakes import FakeLLM, FakeResponse, FakeSession
from test_phase4 import make_job, tailored

SLUG = "acme-backend-engineer"
TODAY = dt.date(2026, 11, 28)
API = "https://api.github.com/users/"


@pytest.fixture
def cfg(tmp_path):
    return Config(
        llm=LLMConfig(models={"extract": "haiku", "analyze": "sonnet", "write": "sonnet"}),
        github=GithubConfig(token_env="CIEEA_TEST_GH_TOKEN"),
        web=WebConfig(user_agent="CIEEA-test/1.0", delay_s=0.0),
        paths=PathsConfig(db=tmp_path / "t.db", runs=tmp_path / "runs"), root=tmp_path,
        networking=NetworkingConfig(school="Boston University"),
    )


def make_research() -> ResearchReport:
    return ResearchReport(
        company=CompanyProfile(name="Acme", github_orgs=["acme-labs"]),
        repos=[
            RepoEvidence(full_name="acme/fleet-api", url="https://github.com/acme/fleet-api",
                         contributors=[
                             Contributor(login="alice", contributions=120,
                                         profile_url="https://github.com/alice"),
                             Contributor(login="bob", contributions=40,
                                         profile_url="https://github.com/bob"),
                             Contributor(login="dependabot[bot]", contributions=300,
                                         profile_url="https://github.com/apps/dependabot")]),
            RepoEvidence(full_name="acme/dashboard", url="https://github.com/acme/dashboard",
                         contributors=[Contributor(login="bob", contributions=5,
                                                   profile_url="https://github.com/bob")]),
        ],
    )


def user(login: str, name: str, company: str | None) -> FakeResponse:
    return FakeResponse(200, json.dumps({"login": login, "name": name, "company": company,
                                         "html_url": f"https://github.com/{login}",
                                         "email": f"{login}@secret.example"}),
                        {"Content-Type": "application/json"})


def session() -> FakeSession:
    return FakeSession({API + "alice": user("alice", "Alice Smith", "@acme"),
                        API + "bob": user("bob", "Bob Jones", "Freelance")})


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.paths.db)
    db.migrate(c)
    job = make_job().model_copy(update={"url": "https://jobs.lever.co/acme/1",
                                        "title": "Senior Backend Engineer"})
    job_id = db.upsert_job(c, SLUG, job.title, job.company, job.url)
    db.save_artifact(c, job_id, "job", job)
    yield c
    c.close()


def fetcher(conn, cfg, sess: FakeSession) -> Fetcher:
    return Fetcher(conn, cfg, session=sess, sleep=lambda s: None)


def query(url: str, key: str) -> str:
    return parse_qs(urlsplit(url).query)[key][0]


# ---- migration -------------------------------------------------------------

def test_migration_4_contacts(conn):
    assert db.schema_version(conn) == 4
    cols = {r[1] for r in conn.execute("PRAGMA table_info(contacts)")}
    assert {"job_id", "category", "who", "why", "find_url", "note_draft", "status",
            "next_action_on", "notes"} <= cols
    db.migrate(conn)
    assert db.schema_version(conn) == 4


# ---- URLs ------------------------------------------------------------------

@pytest.mark.parametrize("words", [
    ["engineering manager", "Acme"], ["R&D", "C++", 'say "hi"'], ["Café Zürich", "a/b?c=d#e"],
])
def test_linkedin_url_encoding(words):
    url = networking.linkedin_people_url(words)
    parts = urlsplit(url)
    assert parts.scheme == "https" and parts.hostname == "www.linkedin.com"
    assert parts.path == "/search/results/people/"
    assert " " not in url and "&" not in parts.query.split("keywords=", 1)[1]
    assert query(url, "keywords") == " ".join(words)


def test_linkedin_url_collapses_whitespace():
    assert networking.linkedin_people_url("  head  of\n platform ").endswith("head%20of%20platform")


def test_xray_url_encoding():
    url = networking.xray_url("Acme & Co", ["technical recruiter"])
    assert urlsplit(url).hostname == "www.google.com"
    assert query(url, "q") == 'site:linkedin.com/in "Acme & Co" "technical recruiter"'
    assert " " not in url and '"' not in url


def test_linkedin_is_never_fetched(conn, cfg):
    sess = FakeSession()
    with pytest.raises(PolicyError):
        fetcher(conn, cfg, sess).get(networking.linkedin_people_url(["Acme"]))
    assert sess.calls == []


# ---- company matching ------------------------------------------------------

@pytest.mark.parametrize("field", ["@acme", "Acme, Inc.", "ACME LLC", "acme inc", " @Acme ",
                                   "@other, @acme", "@foo @acme"])
def test_company_matches(field):
    assert networking.company_matches(field, "Acme")


@pytest.mark.parametrize("field", ["Acme Labs", "Acmes", "", None, "@acme-corp-fans"])
def test_company_does_not_match(field):
    assert not networking.company_matches(field, "Acme")


def test_company_matches_org_alias():
    assert networking.company_matches("@acme-labs", "Acme", ["acme-labs"])
    assert networking.normalize_company("Acme Corp.") == "acme"


def test_maintainers_split_and_cached(conn, cfg):
    sess = session()
    targets = networking.maintainer_targets(fetcher(conn, cfg, sess), make_research().repos, "Acme")
    assert [t.category for t in targets] == [networking.MAINTAINER, networking.COMMUNITY]
    alice, bob = targets
    assert "Alice Smith" in alice.who and urlsplit(alice.find_url).hostname == "www.linkedin.com"
    assert query(alice.find_url, "keywords") == "Alice Smith Acme"
    assert alice.github_url == "https://github.com/alice"
    assert bob.find_url == "https://github.com/bob" and "45 commits" in bob.why
    assert not any("secret.example" in t.model_dump_json() for t in targets)
    assert all("bot" not in u for u in sess.urls())
    first = len(sess.calls)
    networking.maintainer_targets(fetcher(conn, cfg, sess), make_research().repos, "Acme")
    assert len(sess.calls) == first  # served from http_cache
    assert not any("linkedin.com" in u for u in sess.urls())


def test_missing_user_is_skipped(conn, cfg):
    sess = FakeSession({API + "alice": user("alice", "Alice", "@acme")})  # bob -> 404
    targets = networking.maintainer_targets(fetcher(conn, cfg, sess), make_research().repos, "Acme")
    assert [t.who for t in targets] == ["Alice (@alice)"]


# ---- targets ---------------------------------------------------------------

def test_build_targets_priority_order(cfg):
    m = [ContactTarget(category=networking.MAINTAINER, who="A", why="w", find_url="u")]
    targets = networking.build_targets(make_job().model_copy(update={"title": "Senior Backend "
                                                                     "Engineer"}),
                                       make_research(), cfg, m)
    assert [t.category for t in targets] == [networking.MAINTAINER, "team engineer",
                                             "hiring manager", "alumni", "recruiter",
                                             "engineering leader"]
    team = targets[1]
    assert query(team.find_url, "keywords") == "Senior Backend Engineer Python FastAPI Acme"
    assert query(targets[2].find_url, "keywords") == "engineering manager Backend Acme"
    assert "Boston University" in query(targets[3].find_url, "keywords")
    assert all(t.alt_url for t in targets[1:])


def test_alumni_skipped_without_school(cfg):
    plain = dataclasses.replace(cfg, networking=NetworkingConfig())
    cats = [t.category for t in networking.build_targets(make_job(), None, plain)]
    assert "alumni" not in cats and cats[0] == "team engineer"


def test_team_words():
    assert networking.team_words("Senior Backend Engineer (Remote)") == "Backend"
    assert networking.team_words("Staff Software Engineer, Platform II") == "Platform"


# ---- notes -----------------------------------------------------------------

LONG = ("Hi, I'm applying for the Backend Engineer role at Acme. I saw your work on "
        "acme/fleet-api and I build FastAPI services in Python too. Would you be open to a "
        "short chat about how the team works? I'd value your advice on what matters most in "
        "this role and how the platform team approaches testing and deploys.")


def test_trim_note_sentence_boundary():
    assert len(LONG) > 280
    out = networking.trim_note(LONG)
    assert len(out) <= 280 and out.endswith("?") and LONG.startswith(out)


def test_trim_note_word_boundary_without_sentences():
    out = networking.trim_note("word " * 100)
    assert len(out) <= 280 and out.endswith("word")
    assert networking.trim_note("short  note ") == "short note"


def test_draft_notes_one_call_and_length(conn, cfg):
    targets = networking.build_targets(make_job(), None, cfg)
    notes = [LONG] + [f"Note {i}." for i in range(1, len(targets))]
    llm = FakeLLM(conn, cfg, [json.dumps({"notes": notes})])
    out, warnings = networking.draft_notes(llm, make_job(), tailored(), targets)
    assert len(llm.calls) == 1
    assert all(t.note_draft and len(t.note_draft) <= 280 for t in out)
    assert out[1].note_draft == "Note 1."
    assert any("trimmed" in w for w in warnings)
    prompt = llm.calls[0]
    assert "Backend Engineer" in prompt and "team engineer |" in prompt
    assert tailored().summary in prompt


def test_draft_notes_short_reply(conn, cfg):
    targets = networking.build_targets(make_job(), None, cfg)
    llm = FakeLLM(conn, cfg, [json.dumps({"notes": ["Only one."]})])
    out, warnings = networking.draft_notes(llm, make_job(), None, targets)
    assert out[0].note_draft == "Only one." and out[1].note_draft is None
    assert any("expected" in w for w in warnings)


def test_draft_notes_no_llm(cfg):
    targets = networking.build_targets(make_job(), None, cfg)
    out, warnings = networking.draft_notes(None, make_job(), tailored(), targets)
    assert all(t.note_draft is None for t in out) and warnings


# ---- run_contacts and storage ----------------------------------------------

def _seed(conn) -> int:
    job_id = conn.execute("SELECT id FROM jobs WHERE slug = ?", (SLUG,)).fetchone()[0]
    db.save_artifact(conn, job_id, "research", make_research())
    db.save_artifact(conn, job_id, "resume", tailored())
    return job_id


def test_run_contacts_writes_md(conn, cfg):
    job_id = _seed(conn)
    sess = session()
    n = 7  # 2 maintainers + 5 role searches
    llm = FakeLLM(conn, cfg, [json.dumps({"notes": [f"Note {i}." for i in range(n)]})])
    path = networking.run_contacts(conn, cfg, llm, fetcher(conn, cfg, sess), SLUG)
    md = path.read_text(encoding="utf-8")
    assert path == cfg.paths.runs / SLUG / "contacts.md"
    for text in ("Draft connection notes", "Thank-you after connecting", "Referral ask",
                 "https://jobs.lever.co/acme/1", "community maintainer", "> Note 0.",
                 "top 5-10"):
        assert text in md
    assert len(networking.list_contacts(conn, job_id)) == n
    art = db.latest_artifact(conn, job_id, "contacts", ContactList)
    assert art is not None and len(art.targets) == n
    assert not any("linkedin.com" in u for u in sess.urls())

    networking.update_contact(conn, 1, "requested", today=TODAY)
    networking.run_contacts(conn, cfg, llm, fetcher(conn, cfg, sess), SLUG)
    rows = networking.list_contacts(conn, job_id)
    assert len(rows) == n  # re-run does not duplicate; progressed row kept
    assert [r.status for r in rows].count("requested") == 1
    assert len(llm.calls) == 1  # second run hits the LLM cache


def test_run_contacts_no_llm_no_research(conn, cfg):
    llm_free = networking.run_contacts(conn, cfg, None, None, SLUG)
    md = llm_free.read_text(encoding="utf-8")
    assert "_note left for you_" in md and "no research artifact" in md


# ---- follow-up dates -------------------------------------------------------

def _contact(conn, who: str) -> int:
    job_id = conn.execute("SELECT id FROM jobs").fetchone()[0]
    with conn:
        return conn.execute("INSERT INTO contacts (job_id, category, who, why, find_url) "
                            "VALUES (?, 'recruiter', ?, 'w', ?)",
                            (job_id, who, f"https://x/{who}")).lastrowid


def test_requested_sets_follow_up(conn):
    cid = _contact(conn, "a")
    c = networking.update_contact(conn, cid, "requested", today=TODAY)
    assert c.status == "requested" and c.next_action_on == "2026-12-03"
    c = networking.update_contact(conn, cid, "connected", today=TODAY)
    assert c.next_action_on == "2026-12-03"
    assert networking.update_contact(conn, cid, "referred", today=TODAY).next_action_on is None
    with pytest.raises(ValueError):
        networking.update_contact(conn, cid, "spammed")
    with pytest.raises(KeyError):
        networking.update_contact(conn, 999, "requested")


def test_due_outreach(conn):
    old, today, future, done, fresh = (_contact(conn, w) for w in "abcde")
    networking.update_contact(conn, old, "requested", today=TODAY - dt.timedelta(days=8))
    networking.update_contact(conn, today, "requested", today=TODAY - dt.timedelta(days=5))
    networking.update_contact(conn, future, "requested", today=TODAY - dt.timedelta(days=2))
    networking.update_contact(conn, done, "requested", today=TODAY - dt.timedelta(days=9))
    networking.update_contact(conn, done, "referred", today=TODAY)
    due = networking.due_outreach(conn, today=TODAY)
    assert [c.id for c in due] == [old, today]


# ---- CLI -------------------------------------------------------------------

def test_cli_contacted_and_outreach(cfg, conn, monkeypatch, capsys):
    cid = _contact(conn, "a")
    monkeypatch.setattr(cli, "load_config", lambda path=None: cfg)
    assert cli.main(["contacted", str(cid), "--status", "requested"]) == 0
    assert "next action on" in capsys.readouterr().out
    assert cli.main(["outreach"]) == 0
    assert "no outreach due" in capsys.readouterr().out
    assert cli.main(["contacted", "999", "--status", "replied"]) == 1


def test_cli_contacts_no_llm(cfg, conn, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda path=None: cfg)
    monkeypatch.setattr(cli, "Fetcher", lambda c, k: fetcher(c, k, FakeSession()))
    assert cli.main(["contacts", SLUG, "--no-llm"]) == 0
    assert capsys.readouterr().out.strip().endswith("contacts.md")
