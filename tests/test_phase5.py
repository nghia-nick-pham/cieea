"""Phase 5 tests: ATS detection, keyword coverage, profile, screening, packet, tracker. Offline."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3

import pytest

from cieea import apply, cli, db, documents, inputs
from cieea.config import Config, GithubConfig, LLMConfig, PathsConfig, WebConfig
from cieea.schemas import CoverLetter, JobPosting, Packet, Profile
from fakes import FakeLLM
from test_phase4 import _outcome, letter, make_gaps, make_job, make_master, tailored

SLUG = "acme-backend-engineer"
TODAY = dt.date(2026, 11, 28)
GH_URL = "https://job-boards.greenhouse.io/acme/jobs/123"

HAND_TEX = r"""\documentclass{article}
\usepackage{hyperref} % Kubernetes in the preamble does not count
\begin{document}
\section*{Skills}
\textbf{Languages:} Python, C++, SQL\par
\begin{itemize}
  \item Built \textbf{FastAPI} services for R\&D teams. % Kubernetes in a comment
  \item Wrote CI/CD pipelines with GitHub\_Actions.\\[2pt]
\end{itemize}
\end{document}
"""


@pytest.fixture
def cfg(tmp_path):
    return Config(
        llm=LLMConfig(models={"extract": "haiku", "analyze": "sonnet", "write": "sonnet"}),
        github=GithubConfig(token_env="CIEEA_TEST_GH_TOKEN"),
        web=WebConfig(user_agent="CIEEA-test/1.0", delay_s=0.0),
        paths=PathsConfig(db=tmp_path / "t.db", runs=tmp_path / "runs"), root=tmp_path,
    )


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.paths.db)
    db.migrate(c)
    job = make_job().model_copy(update={"url": GH_URL})
    job_id = db.upsert_job(c, SLUG, job.title, job.company, job.url)
    db.save_artifact(c, job_id, "job", job)
    yield c
    c.close()


def write_profile(cfg, text: str) -> None:
    path = cfg.root / "data" / "profile.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


PROFILE_YAML = """work_authorization: "Authorized to work in the US"
needs_sponsorship: false
earliest_start: "2 weeks notice"
relocation: "Open to Boston or remote"
salary_expectation: null
links: {GitHub: "https://github.com/janedoe"}
"""


# ---- migration -------------------------------------------------------------

def test_migration_3_applications(conn):
    assert db.schema_version(conn) >= 3
    cols = {r[1] for r in conn.execute("PRAGMA table_info(applications)")}
    assert {"job_id", "channel", "applied_on", "status", "follow_up_on",
            "resume_version", "notes"} <= cols
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("INSERT INTO applications (job_id, channel) VALUES (1, 'fax')")


# ---- ATS and channel -------------------------------------------------------

@pytest.mark.parametrize("url, ats", [
    ("https://boards.greenhouse.io/acme/jobs/1", "greenhouse"),
    (GH_URL, "greenhouse"),
    ("https://jobs.lever.co/acme/abc-123", "lever"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/External/job/1", "workday"),
    ("https://jobs.ashbyhq.com/acme/uuid", "ashby"),
    ("https://jobs.smartrecruiters.com/Acme/7434", "smartrecruiters"),
    ("https://www.linkedin.com/jobs/view/1", None),
    ("https://greenhouse.io.evil.example/x", None),
    (None, None),
])
def test_detect_ats(url, ats):
    assert apply.detect_ats(url) == ats


def test_recommend_channel():
    job = JobPosting(title="Eng", url=GH_URL)
    channel, reason = apply.recommend_channel(job, apply.detect_ats(job.url))
    assert channel == "company_site" and "Greenhouse" in reason and "\n" not in reason
    li = JobPosting(title="Eng", url="https://www.linkedin.com/jobs/view/1")
    assert apply.recommend_channel(li, None)[0] == "linkedin"
    li_site = li.model_copy(update={"company_website": "https://acme.example"})
    channel, reason = apply.recommend_channel(li_site, None)
    assert channel == "company_site" and "LinkedIn" in reason
    assert apply.recommend_channel(JobPosting(title="Eng", url="https://indeed.com/v/1"),
                                   None)[0] == "indeed"
    assert apply.recommend_channel(JobPosting(title="Eng"), None)[0] == "other"


# ---- keyword coverage ------------------------------------------------------

def test_strip_latex():
    text = apply.strip_latex(HAND_TEX)
    assert "\\" not in text and "{" not in text and "Kubernetes" not in text
    assert "R&D" in text and "GitHub_Actions" in text and "Built FastAPI services" in text


def test_keyword_coverage_hand_count():
    keywords = ["Python", "c++", "FastAPI", "R&D", "CI/CD", "GitHub_Actions",
                "Kubernetes", "Java", "SQL Server", "Python"]
    cov = apply.keyword_coverage(HAND_TEX, keywords)
    assert cov.found == ["Python", "c++", "FastAPI", "R&D", "CI/CD", "GitHub_Actions"]
    assert cov.missing == ["Kubernetes", "Java", "SQL Server"]
    assert cov.ratio == "6/9"


def test_keyword_coverage_on_rendered_resume(tmp_path):
    documents.render(tmp_path, make_job(), make_master(), _outcome(), letter())
    tex = (tmp_path / "resume.tex").read_text(encoding="utf-8")
    cov = apply.keyword_coverage(tex, ["Python", "FastAPI", "PostgreSQL", "Kafka"])
    assert cov.missing == ["Kafka"] and cov.ratio == "3/4"


# ---- profile ---------------------------------------------------------------

def test_load_profile_null_and_missing(cfg, tmp_path):
    write_profile(cfg, PROFILE_YAML)
    p = apply.load_profile(cfg.root / "data" / "profile.yaml")
    assert p.salary_expectation is None and p.needs_sponsorship is False
    assert apply.profile_value(p, "needs_sponsorship") == "No"
    empty = apply.load_profile(tmp_path / "nope.yaml")
    assert empty == Profile()


# ---- screening answers -----------------------------------------------------

def test_screening_answers(conn, cfg):
    profile = Profile(work_authorization="Authorized to work in the US", needs_sponsorship=False)
    questions = ["What are your salary expectations?",
                 "Will you now or in the future require visa sponsorship?",
                 "What is your gender?",
                 "Describe a backend system you built.",
                 "Why do you want to work here?"]
    long = " ".join(["word"] * 150)
    reply = {"answers": [
        {"question": questions[3], "answer": "I built a FastAPI service in Python."},
        {"question": questions[4], "answer": long},
    ]}
    fake = FakeLLM(conn, cfg, [json.dumps(reply)])
    answers, warnings = apply.screening_answers(fake, questions, tailored(), profile, make_master())
    assert len(fake.calls) == 1
    prompt = fake.calls[0]
    assert questions[3] in prompt and questions[4] in prompt
    assert not any(q in prompt for q in questions[:3])        # sensitive questions never sent
    assert "Authorized to work" not in prompt                  # sensitive profile values neither
    assert [a.question for a in answers] == questions
    assert answers[0].answer.startswith(apply.LEFT)          # salary null -> left for you
    assert answers[1].answer == "No"                          # from profile only
    assert answers[2].answer.startswith(apply.LEFT)          # demographics never answered
    assert answers[3].answer == "I built a FastAPI service in Python."
    assert len(answers[4].answer.split()) == 120
    assert any("truncated" in w for w in warnings)


def test_screening_all_sensitive_makes_no_call(conn, cfg):
    fake = FakeLLM(conn, cfg, ["{}"])
    answers, _ = apply.screening_answers(fake, ["Desired salary?"], None,
                                         Profile(salary_expectation="150000"))
    assert fake.calls == [] and answers[0].answer == "150000"


# ---- packet ----------------------------------------------------------------

def _setup_docs(conn, cfg, pdfs: bool) -> None:
    job_id = apply._job_id(conn, SLUG)
    db.save_artifact(conn, job_id, "gaps", make_gaps())
    db.save_artifact(conn, job_id, "resume", tailored())
    db.save_artifact(conn, job_id, "cover_letter", letter())
    out = cfg.paths.runs / SLUG
    documents.render(out, make_job(), make_master(), _outcome(), letter())
    inputs.save_master(make_master(), cfg.root / "data" / "master_resume.yaml")
    if pdfs:
        (out / "resume.pdf").write_bytes(b"%PDF-1.5 resume")
        (out / "cover_letter.pdf").write_bytes(b"%PDF-1.5 letter")


def test_build_packet_with_pdfs(conn, cfg):
    _setup_docs(conn, cfg, pdfs=True)
    write_profile(cfg, PROFILE_YAML)
    path = apply.build_packet(conn, cfg, SLUG)
    md = path.read_text(encoding="utf-8")
    for heading in ("## 1. Recommended channel", "## 2. Files", "## 3. Keyword check",
                    "## 4. Ready-to-paste fields", "## 5. Screening answers", "## 6. Checklist"):
        assert heading in md
    out = cfg.paths.runs / SLUG
    assert (out / "Jane_Doe_Resume_Acme.pdf").read_bytes() == b"%PDF-1.5 resume"
    assert (out / "Jane_Doe_CoverLetter_Acme.pdf").is_file()
    assert "company_site" in md and "Greenhouse" in md
    assert "2/2 keywords" in md
    assert "**Salary expectation:** _left for you_" in md
    assert "**Needs sponsorship:** No" in md
    assert letter().body[0].split(".")[0] in md              # why this company
    assert "- [ ] Confirmation email saved" in md
    job_id = apply._job_id(conn, SLUG)
    saved = db.latest_artifact(conn, job_id, "packet", Packet)
    assert saved.channel == "company_site" and len(saved.files) == 2


def test_build_packet_without_pdfs_or_profile(conn, cfg):
    _setup_docs(conn, cfg, pdfs=False)
    md = apply.build_packet(conn, cfg, SLUG).read_text(encoding="utf-8")
    assert "export the PDFs from Overleaf" in md
    assert "**Work authorization:** _left for you_" in md
    assert "**Salary expectation:** _left for you_" in md


def test_pdf_names():
    assert apply.pdf_names("Jane Q. Doe", "Acme Corp, Inc.")["resume.pdf"] == \
        "Jane_Doe_Resume_AcmeCorpInc.pdf"
    assert apply.pdf_names("Nghĩa Phạm", None)["cover_letter.pdf"] == \
        "Nghia_Pham_CoverLetter.pdf"


def test_why_company():
    lt = CoverLetter(body=["One. Two! Three? Four.", "Other"])
    assert apply.why_company(lt) == "One. Two! Three?"
    assert apply.why_company(None) is None


# ---- tracker ---------------------------------------------------------------

def test_record_application_defaults(conn):
    job_id = apply._job_id(conn, SLUG)
    db.save_artifact(conn, job_id, "resume", tailored())
    db.save_artifact(conn, job_id, "resume", tailored())
    app = apply.record_application(conn, SLUG, "company_site", today=TODAY)
    assert app.applied_on == "2026-11-28" and app.follow_up_on == "2026-12-05"
    assert app.resume_version == 2 and app.status == "applied"
    assert conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()[0] == "applied"
    with pytest.raises(ValueError):
        apply.record_application(conn, SLUG, "fax")
    with pytest.raises(KeyError):
        apply.record_application(conn, "nope", "other")


def test_due_followups(conn):
    db.upsert_job(conn, "other-job", "Data Engineer", "Other")
    db.upsert_job(conn, "third-job", "SRE", "Third")
    old = apply.record_application(conn, SLUG, "company_site", TODAY - dt.timedelta(days=8))
    apply.record_application(conn, "other-job", "linkedin", TODAY - dt.timedelta(days=3))
    gone = apply.record_application(conn, "third-job", "indeed", TODAY - dt.timedelta(days=10))
    conn.execute("UPDATE applications SET status = 'interview' WHERE id = ?", (gone.id,))
    due = apply.due_followups(conn, today=TODAY)
    assert [a.id for a in due] == [old.id]
    assert [a.slug for a in apply.list_applications(conn, "interview")] == ["third-job"]
    assert len(apply.list_applications(conn)) == 3


# ---- CLI -------------------------------------------------------------------

def test_cli_tracking(conn, cfg, capsys, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda path: cfg)
    assert cli.main(["applied", SLUG, "--channel", "company_site", "--date", "2020-01-01"]) == 0
    assert "follow up on 2020-01-08" in capsys.readouterr().out
    assert cli.main(["tracker", "--csv"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("slug,company,title,channel") and out[1].startswith(SLUG + ",Acme")
    assert cli.main(["tracker", "--status", "interview"]) == 0
    assert SLUG not in capsys.readouterr().out
    assert cli.main(["followups"]) == 0                       # 2020 follow-up is overdue
    assert SLUG in capsys.readouterr().out


def test_cli_open_and_packet(conn, cfg, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "load_config", lambda path: cfg)
    opened: list[str] = []
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    assert cli.main(["open", SLUG]) == 0 and opened == [GH_URL]
    _setup_docs(conn, cfg, pdfs=False)
    q = tmp_path / "q.txt"
    q.write_text("Expected salary?\n\n", encoding="utf-8")
    fake = FakeLLM(conn, cfg, ["{}"])
    built: list[object] = []
    monkeypatch.setattr(cli, "LLM", lambda c, k: built.append(1) or fake)
    assert cli.main(["packet", SLUG]) == 0 and built == []   # no questions -> no LLM at all
    assert cli.main(["packet", SLUG, "--questions", str(q)]) == 0
    md = (cfg.paths.runs / SLUG / "packet.md").read_text(encoding="utf-8")
    assert "**Q: Expected salary?**" in md and fake.calls == []
