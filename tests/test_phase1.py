"""Phase 1 tests: job posting and master resume inputs. Offline only (FakeLLM)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from cieea import cli, db, inputs
from cieea.config import load_config
from cieea.schemas import Bullet, JobPosting, MasterResume, ResumeEntry
from fakes import FakeLLM

REPO = Path(__file__).resolve().parents[1]
FIX = Path(__file__).resolve().parent / "fixtures"

JOB_REPLY = {
    "title": "Senior Backend Engineer",
    "company": "Acme Robotics",
    "location": "Boston, MA (Hybrid)",
    "url": None,
    "company_website": None,
    "seniority": "senior",
    "summary": "Build the APIs behind warehouse robots.",
    "responsibilities": ["Design and run Python services on AWS",
                         "Own our PostgreSQL schema and migrations"],
    "requirements": [
        {"text": "5+ years of backend experience with Python", "kind": "experience",
         "must_have": True, "keywords": ["Python"]},
        {"text": "Strong SQL and PostgreSQL experience", "kind": "skill",
         "must_have": True, "keywords": ["SQL", "PostgreSQL"]},
        {"text": "Kubernetes in production", "kind": "skill",
         "must_have": False, "keywords": ["Kubernetes"]},
        {"text": "Go", "kind": "skill", "must_have": False, "keywords": ["Go"]},
    ],
    "tech_stack": ["Python", "AWS", "PostgreSQL", "Docker", "Kubernetes", "Go"],
}

RESUME_REPLY = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 555 0100",
    "location": "Boston, MA",
    "links": {},
    "summary": None,
    "skills": {"Languages": ["Python", "SQL"]},
    "experience": [{
        "id": "exp1", "title": "Software Engineer", "org": "Acme Corp", "location": "Remote",
        "start": "2022-06", "end": "present",
        "bullets": [
            {"id": "exp1.b1", "text": "Built a FastAPI service handling 2M requests/day "
             "with p95 latency under 120 ms.", "skills": ["Python", "FastAPI"]},
            {"id": "exp1.b2", "text": "Cut AWS costs by 30% by moving batch jobs to spot "
             "instances.", "skills": ["AWS"]},
        ],
    }],
    "projects": [{
        "id": "proj1", "title": "Pipeline Kit", "org": "Open source",
        "start": "2021-01", "end": "2021-12",
        "bullets": [{"id": "proj1.b1", "text": "Wrote a Python ETL library with PostgreSQL "
                     "and Docker support.", "skills": ["Python", "PostgreSQL", "Docker"]}],
    }],
    "education": [{"id": "edu1", "title": "B.Sc. Computer Science", "org": "State University",
                   "start": "2016-09", "end": "2020-06", "bullets": []}],
    "certifications": [],
}


@pytest.fixture
def cfg(tmp_path):
    shutil.copy(REPO / "config.example.yaml", tmp_path / "config.example.yaml")
    return load_config(root=tmp_path)


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.paths.db)
    db.migrate(c)
    yield c
    c.close()


def fake(conn, cfg, tmp_path, reply):
    return FakeLLM(conn, cfg, [json.dumps(reply)], workdir=tmp_path / "claude-cwd")


# ---- job cleaning ----------------------------------------------------------

def test_clean_job_text_whitespace_duplicates_and_cap():
    text = (FIX / "job_backend.txt").read_text(encoding="utf-8")
    cleaned = inputs.clean_job_text(text)
    assert cleaned.count("Apply Save") == 1
    assert "Acme Robotics · Boston, MA (Hybrid)" in cleaned
    assert "a Senior Backend Engineer" in cleaned
    assert "\n\n\n" not in cleaned and not cleaned.startswith("\n")
    assert len(inputs.clean_job_text("word " * 10000)) <= inputs.MAX_JOB_CHARS


def test_slugify():
    assert inputs.slugify("Acme Robotics", "Senior Backend Engineer") == \
        "acme-robotics-senior-backend-engineer"
    assert inputs.slugify("C++ & Co.", "Sr. Dev (Remote)") == "c-co-sr-dev-remote"


# ---- add_job ---------------------------------------------------------------

def test_add_job_parses_must_have_and_saves_artifact(conn, cfg, tmp_path):
    llm = fake(conn, cfg, tmp_path, JOB_REPLY)
    slug = inputs.add_job(conn, llm, FIX / "job_backend.txt", url="https://acme.example/jobs/1")
    assert slug == "acme-robotics-senior-backend-engineer"
    assert len(llm.calls) == 1
    assert "Apply Save\n" in llm.calls[0] and llm.calls[0].count("Apply Save") == 1

    posting = inputs.get_job(conn, slug)
    assert posting.url == "https://acme.example/jobs/1"
    nice = {r.text for r in posting.requirements if not r.must_have}
    assert nice == {"Kubernetes in production", "Go"}
    job = conn.execute("SELECT * FROM jobs WHERE slug = ?", (slug,)).fetchone()
    assert (job["title"], job["company"], job["url"]) == (
        "Senior Backend Engineer", "Acme Robotics", "https://acme.example/jobs/1")


def test_add_job_twice_reuses_llm_cache(conn, cfg, tmp_path):
    llm = fake(conn, cfg, tmp_path, JOB_REPLY)
    first = inputs.add_job(conn, llm, FIX / "job_backend.txt")
    second = inputs.add_job(conn, llm, FIX / "job_backend.txt", url="https://x.example/1")
    assert first == second
    assert len(llm.calls) == 1
    hits = [r[0] for r in conn.execute("SELECT cache_hit FROM usage ORDER BY id")]
    assert hits == [0, 1]
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    versions = conn.execute("SELECT version FROM artifacts WHERE kind='job'").fetchall()
    assert [v[0] for v in versions] == [1, 2]


def test_get_job_unknown_slug(conn):
    with pytest.raises(KeyError):
        inputs.get_job(conn, "nope")


def test_render_job_md_sections():
    md = inputs.render_job_md(JobPosting.model_validate(JOB_REPLY))
    assert md.startswith("# Senior Backend Engineer - Acme Robotics")
    must, nice = md.split("## Must have")[1].split("## Nice to have")
    assert "PostgreSQL" in must and "Kubernetes" not in must
    assert "Kubernetes in production" in nice


# ---- resume ----------------------------------------------------------------

def test_strip_tex_removes_preamble_and_comments():
    body = inputs.strip_tex((FIX / "resume.tex").read_text(encoding="utf-8"))
    assert "documentclass" not in body and "usepackage" not in body
    assert "TODO" not in body and "contact line" not in body and "trailing note" not in body
    assert r"30\% by moving" in body
    assert body.startswith(r"\begin{center}")
    assert inputs.strip_tex("a \\\\% comment\nb") == "a \\\\\nb"


def test_import_resume_writes_yaml_and_protects_file(conn, cfg, tmp_path):
    out = tmp_path / "data" / "master_resume.yaml"
    llm = fake(conn, cfg, tmp_path, RESUME_REPLY)
    master = inputs.import_resume(llm, FIX / "resume.tex", out)
    assert "documentclass" not in llm.calls[0] and "FastAPI service" in llm.calls[0]
    loaded = inputs.load_master(out)
    assert loaded == master and inputs.validate_master(loaded) == []

    out.write_text("hand edited\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        inputs.import_resume(llm, FIX / "resume.tex", out)
    assert out.read_text(encoding="utf-8") == "hand edited\n"
    assert len(llm.calls) == 1

    inputs.import_resume(llm, FIX / "resume.tex", out, force=True)
    assert inputs.load_master(out) == master
    assert len(llm.calls) == 1  # served from cache


def test_master_helpers():
    m = MasterResume.model_validate(RESUME_REPLY)
    assert set(m.all_bullets()) == {"exp1.b1", "exp1.b2", "proj1.b1"}
    assert m.all_skills() == {"python", "sql", "fastapi", "aws", "postgresql", "docker"}


def test_validate_master_catches_problems():
    m = MasterResume(name="X", experience=[
        ResumeEntry(id="exp1", start="2022-6", end="present",
                    bullets=[Bullet(id="exp1.b1", text="ok"), Bullet(id="exp2.b1", text=" ")]),
        ResumeEntry(id="exp1", start="2020-01", end="Present",
                    bullets=[Bullet(id="exp1.b1", text="dup")]),
    ])
    problems = inputs.validate_master(m)
    assert "duplicate id exp1" in problems
    assert "duplicate id exp1.b1" in problems
    assert any("exp2.b1 does not start with" in p for p in problems)
    assert "bullet exp2.b1 is empty" in problems
    assert any("'2022-6'" in p for p in problems)
    assert len(problems) == 5


def test_yaml_dates_are_coerced(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text("name: X\nexperience:\n  - id: exp1\n    start: 2022-06\n    end: 2023\n"
                    "    bullets: []\n", encoding="utf-8")
    entry = inputs.load_master(path).experience[0]
    assert (entry.start, entry.end) == ("2022-06", "2023")
    assert any("'2023'" in p for p in inputs.validate_master(inputs.load_master(path)))


# ---- cli -------------------------------------------------------------------

def test_cli_validate_resume_exit_codes(tmp_path, capsys):
    good = tmp_path / "good.yaml"
    good.write_text(yaml.safe_dump(RESUME_REPLY), encoding="utf-8")
    shutil.copy(REPO / "config.example.yaml", tmp_path / "c.yaml")
    assert cli.main(["--config", str(tmp_path / "c.yaml"), "validate-resume", str(good)]) == 0
    bad = dict(RESUME_REPLY, projects=[dict(RESUME_REPLY["projects"][0], id="exp1")])
    good.write_text(yaml.safe_dump(bad), encoding="utf-8")
    assert cli.main(["--config", str(tmp_path / "c.yaml"), "validate-resume", str(good)]) == 1
    assert "duplicate id exp1" in capsys.readouterr().err


def test_cli_show_job_writes_markdown(conn, cfg, tmp_path, monkeypatch, capsys):
    slug = inputs.add_job(conn, fake(conn, cfg, tmp_path, JOB_REPLY), FIX / "job_backend.txt")
    monkeypatch.setattr(cli, "load_config", lambda path: cfg)
    assert cli.main(["show-job", slug]) == 0
    out = cfg.paths.runs / slug / "job.md"
    assert "## Nice to have" in out.read_text(encoding="utf-8")
    assert cli.main(["show-job", "missing"]) == 1
