"""Phase 4 tests: escaping, the anti-fabrication gate, fallback, cover letter, rendering. Offline."""

from __future__ import annotations

import json
import shutil
import subprocess
import zipfile

import pytest

from cieea import cli, db, documents, inputs
from cieea.config import Config, GithubConfig, LLMConfig, PathsConfig, WebConfig
from cieea.schemas import (
    Bullet, CompanyProfile, CoverLetter, GapItem, GapReport, JobPosting, MasterResume,
    Requirement, RepoEvidence, ResearchReport, ResumeEntry, TailoredBullet, TailoredEntry,
    TailoredResume,
)
from fakes import FakeLLM

SLUG = "acme-backend-engineer"
B3 = "Designed PostgreSQL schemas for billing & invoicing (R&D_team, 100% coverage, $0 #1)."


def make_master() -> MasterResume:
    return MasterResume(
        name="Jane Doe", email="jane_doe@example.com", location="Boston, MA",
        links={"GitHub": "https://github.com/janedoe"},
        summary="Backend engineer focused on Python services.",
        skills={"Languages": ["Python", "SQL"], "Frameworks": ["FastAPI", "Flask"],
                "Infra": ["Docker", "Terraform", "AWS"], "Databases": ["PostgreSQL"]},
        experience=[
            ResumeEntry(id="exp1", title="Software Engineer", org="Acme Corp", start="2022-06",
                        end="present", bullets=[
                Bullet(id="exp1.b1", text="Built a FastAPI service in Python handling 2M "
                       "requests/day with p95 latency under 120 ms.",
                       skills=["Python", "FastAPI", "AWS"]),
                Bullet(id="exp1.b2", text="Cut deploy time from 30 to 8 minutes by "
                       "containerising services with Docker.", skills=["Docker"]),
                Bullet(id="exp1.b3", text=B3, skills=["PostgreSQL"]),
                Bullet(id="exp1.b4", text="Wrote Terraform modules for staging environments.",
                       skills=["Terraform"]),
                Bullet(id="exp1.b5", text="Mentored two interns."),
                Bullet(id="exp1.b6", text="Ran weekly code reviews."),
            ]),
            ResumeEntry(id="exp2", title="Junior Developer", org="Old Co", start="2020-01",
                        end="2022-05", bullets=[
                Bullet(id="exp2.b1", text="Maintained Flask apps in Python.",
                       skills=["Python", "Flask"]),
            ]),
        ],
        projects=[ResumeEntry(id="proj1", title="Test Toolkit", bullets=[
            Bullet(id="proj1.b1", text="Wrote a pytest suite with 95% coverage.",
                   skills=["pytest"]),
        ])],
        education=[ResumeEntry(id="edu1", title="BSc Computer Science", org="State University",
                               start="2016", end="2020")],
        certifications=["AWS Certified Developer - Associate"],
    )


def make_job() -> JobPosting:
    return JobPosting(title="Backend Engineer", company="Acme",
                      requirements=[Requirement(text="Python APIs", keywords=["Python"])],
                      tech_stack=["Python", "FastAPI", "PostgreSQL"])


def make_gaps() -> GapReport:
    return GapReport(match_score=80, verdict="rewrite_only", verdict_reason="ok",
                     keywords_to_surface=["Python", "FastAPI"],
                     items=[GapItem(requirement="Python APIs", status="strong",
                                    resume_evidence=["exp1.b1"], action="reword",
                                    detail="say REST APIs")])


def make_research() -> ResearchReport:
    return ResearchReport(
        company=CompanyProfile(
            name="Acme", website="https://acme.example", sources=["https://acme.example/about"],
            about="Acme builds fleet management software.",
            engineering_signals=["Runs 300 services in production [https://acme.example/blog]"]),
        repos=[RepoEvidence(full_name="acme/fleet-api", url="https://github.com/acme/fleet-api",
                            description="Fleet API")],
    )


def good_tailored() -> dict:
    return {
        "summary": "Backend engineer building Python and FastAPI services on AWS.",
        "skills": {"Backend": ["Python", "FastAPI", "PostgreSQL"], "Infra": ["Docker", "AWS"]},
        "experience": [
            {"source_id": "exp1", "bullets": [
                {"source_id": "exp1.b1", "text": "Built a Python FastAPI service serving 2M "
                 "requests/day at p95 under 120 ms."},
                {"source_id": "exp1.b2", "text": "Containerised services with Docker, cutting "
                 "deploy time from 30 to 8 minutes."},
                {"source_id": "exp1.b3", "text": B3},
            ]},
            {"source_id": "exp2", "bullets": [
                {"source_id": "exp2.b1", "text": "Maintained Python Flask apps."}]},
        ],
        "projects": [{"source_id": "proj1", "bullets": [
            {"source_id": "proj1.b1", "text": "Built a pytest suite reaching 95% coverage."}]}],
        "include_education_ids": ["edu1"],
    }


def bad_tailored() -> dict:
    data = good_tailored()
    data["summary"] = "Engineer with 10 years of Rust experience."
    data["skills"]["Backend"].append("Rust")
    exp1 = data["experience"][0]["bullets"]
    exp1[0]["text"] = "Cut cloud cost 40% by running FastAPI services on Kubernetes."
    exp1.append({"source_id": "exp1.b99", "text": "Invented."})
    data["experience"][1]["bullets"].append({"source_id": "exp1.b5", "text": "Mentored interns."})
    data["experience"].append({"source_id": "exp9", "bullets": []})
    data["include_education_ids"].append("edu9")
    return data


PARA = " ".join(["I build reliable backend services with Python and FastAPI every day."] * 11)


def good_letter() -> dict:
    return {
        "recipient": "Hiring Team", "opening": "Dear Hiring Team,",
        "body": ["Acme builds fleet management software and runs 300 services in production.",
                 PARA, PARA, "At Acme Corp I built a service handling 2M requests/day."],
        "closing": "Sincerely,",
        "facts_used": [{"claim": "Acme builds fleet management software",
                        "source_url": "https://acme.example/about/"}],
    }


def tailored(data: dict | None = None) -> TailoredResume:
    return TailoredResume.model_validate(data or good_tailored())


def rules(t: TailoredResume, master: MasterResume | None = None) -> set[tuple[str, str]]:
    return {(v.rule, v.where) for v in documents.validate_tailored(t, master or make_master())}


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
    job_id = db.upsert_job(c, SLUG, "Backend Engineer", "Acme")
    db.save_artifact(c, job_id, "job", make_job())
    db.save_artifact(c, job_id, "gaps", make_gaps())
    db.save_artifact(c, job_id, "research", make_research())
    inputs.save_master(make_master(), cfg.root / "data" / "master_resume.yaml")
    yield c
    c.close()


# ---- escaping --------------------------------------------------------------


def test_tex_escape_specials():
    assert documents.tex_escape(r"a & b % c $ d # e _ f { g } h ~ i ^ j \ k") == (
        r"a \& b \% c \$ d \# e \_ f \{ g \} h \textasciitilde{} i "
        r"\textasciicircum{} j \textbackslash{} k")
    assert documents.tex_escape(None) == ""
    assert documents.tex_escape(42) == "42"
    assert documents.tex_escape(documents.Tex(r"\textbf{x}")) == r"\textbf{x}"


def test_safe_url_only_escapes_percent_and_hash():
    url = "https://x.example/a_b~c?q=1%20&d#top"
    assert documents.safe_url(url) == r"https://x.example/a_b~c?q=1\%20&d\#top"
    assert isinstance(documents.safe_url(url), documents.Tex)


def test_env_delimiters_and_finalize():
    env = documents.make_env()
    tpl = env.from_string("((= note =))((* for x in xs *))[((( x )))]((* endfor *))"
                          r"\href{((( u|safe_url )))}{((( u )))}")
    out = tpl.render(xs=["50%", "a_b", None], u="https://x.example/#a_b")
    assert out == r"[50\%][a\_b][]\href{https://x.example/\#a_b}{https://x.example/\#a\_b}"


def test_numbers_and_techs():
    assert documents.numbers("2M req, 1,200 users, 40% off, 120 ms, 3k+") == \
        {"2m", "1200", "40%", "120", "3k"}
    assert "kubernetes" in documents.techs("deployed on k8s")


# ---- validation rules ------------------------------------------------------


def test_clean_reply_has_no_violations():
    assert documents.validate_tailored(tailored(), make_master()) == []


def test_source_rules():
    found = rules(tailored(bad_tailored()))
    assert ("source", "exp1/exp1.b99") in found        # unknown bullet
    assert ("source", "exp2/exp1.b5") in found         # bullet from another entry
    assert ("source", "experience exp9") in found      # unknown entry
    assert ("source", "education edu9") in found       # unknown education id
    dup = good_tailored()
    dup["experience"][0]["bullets"].append({"source_id": "exp1.b1", "text": "Built it again."})
    assert ("source", "exp1/exp1.b1") in rules(tailored(dup))


def test_new_number_is_caught():
    data = good_tailored()
    data["experience"][0]["bullets"][1]["text"] = "Cut cost 40% with Docker."
    assert ("numbers", "exp1/exp1.b2") in rules(tailored(data))


def test_new_technology_is_caught():
    data = good_tailored()
    data["experience"][0]["bullets"][1]["text"] = "Containerised services with Docker on Kubernetes."
    vs = documents.validate_tailored(tailored(data), make_master())
    assert [(v.rule, v.where) for v in vs] == [("tech", "exp1/exp1.b2")]
    assert "kubernetes" in vs[0].detail


def test_skill_tag_supports_tech():
    data = good_tailored()  # AWS is only a skill tag of exp1.b1, not in its text
    data["experience"][0]["bullets"][0]["text"] = "Built a Python FastAPI service on AWS."
    assert rules(tailored(data)) == set()


def test_skills_section_subset():
    data = good_tailored()
    data["skills"]["Backend"] += ["Rust", "postgres"]  # alias of a master skill is fine
    assert rules(tailored(data)) == {("skills", "skills/Backend")}


def test_length_rules():
    data = good_tailored()
    data["experience"][0]["bullets"][2]["text"] = B3 + " " + "x" * 220
    assert ("length", "exp1/exp1.b3") in rules(tailored(data))

    six = good_tailored()
    six["experience"][0]["bullets"] = [
        {"source_id": f"exp1.b{i}", "text": b.text}
        for i, b in enumerate(make_master().experience[0].bullets, start=1)]
    assert ("length", "exp1") in rules(tailored(six))

    big = MasterResume(name="X", experience=[
        ResumeEntry(id=f"exp{n}", bullets=[Bullet(id=f"exp{n}.b{i}", text=f"Did task {n}{i}.")
                                           for i in range(1, 5)]) for n in range(1, 6)])
    many = TailoredResume(experience=[
        TailoredEntry(source_id=e.id, bullets=[TailoredBullet(source_id=b.id, text=b.text)
                                               for b in e.bullets]) for e in big.experience])
    assert rules(many, big) == {("length", "resume")}  # 20 bullets > 16


def test_summary_facts():
    data = good_tailored()
    data["summary"] = "Engineer with 10 years of Kubernetes experience."
    vs = [v for v in documents.validate_tailored(tailored(data), make_master())]
    assert {v.rule for v in vs} == {"summary"} and len(vs) == 2
    data["summary"] = "Python engineer whose services handle 2M requests/day."
    assert rules(tailored(data)) == set()


# ---- fallback --------------------------------------------------------------


def test_fallback_reverts_and_drops():
    master = make_master()
    fixed, warnings, fallback = documents.apply_fallback(tailored(bad_tailored()), master)
    assert documents.validate_tailored(fixed, master) == []
    exp1 = fixed.experience[0].bullets
    assert exp1[0].text == master.experience[0].bullets[0].text  # 40% / Kubernetes bullet
    assert "exp1.b1" in fallback and "40%" in fallback["exp1.b1"]
    assert [b.source_id for b in exp1] == ["exp1.b1", "exp1.b2", "exp1.b3"]
    assert [b.source_id for b in fixed.experience[1].bullets] == ["exp2.b1"]
    assert [e.source_id for e in fixed.experience] == ["exp1", "exp2"]
    assert "Rust" not in fixed.skills["Backend"]
    assert fixed.summary == master.summary
    assert fixed.include_education_ids == ["edu1"]
    text = "\n".join(warnings)
    for needle in ("exp1.b99", "exp9", "Rust", "edu9", "summary", "exp1.b5"):
        assert needle in text


def test_fallback_trims_and_orders():
    data = good_tailored()
    data["experience"].reverse()  # model put the older role first
    data["experience"][1]["bullets"] = [
        {"source_id": f"exp1.b{i}", "text": b.text}
        for i, b in enumerate(make_master().experience[0].bullets, start=1)]
    fixed, warnings, _ = documents.apply_fallback(tailored(data), make_master())
    assert [e.source_id for e in fixed.experience] == ["exp1", "exp2"]
    assert len(fixed.experience[0].bullets) == 5 and any("trimmed exp1" in w for w in warnings)


# ---- tailoring flow --------------------------------------------------------


def test_tailor_prompt_contents():
    prompt = documents.build_tailor_prompt(make_job(), make_gaps(), make_master())
    assert "Backend Engineer at Acme" in prompt
    assert "exp1.b1: Built a FastAPI service" in prompt and "[Python, FastAPI, AWS]" in prompt
    assert "exp1 (Software Engineer, Acme Corp, 2022-06 - Present)" in prompt
    assert '["Python","FastAPI"]' in prompt and "say REST APIs" in prompt
    assert "edu1 (BSc Computer Science" in prompt


def test_repair_then_valid(conn, cfg):
    fake = FakeLLM(conn, cfg, [json.dumps(bad_tailored()), json.dumps(good_tailored())])
    out = documents.tailor_validated(fake, make_job(), make_gaps(), make_master())
    assert len(fake.calls) == 2 and out.repaired
    assert "IT BROKE THESE RULES" in fake.calls[1] and "[numbers] exp1/exp1.b1" in fake.calls[1]
    assert out.fallback == {} and out.warnings == []
    assert out.resume == tailored()


def test_repair_still_bad_falls_back(conn, cfg):
    fake = FakeLLM(conn, cfg, [json.dumps(bad_tailored())])
    out = documents.tailor_validated(fake, make_job(), make_gaps(), make_master())
    assert len(fake.calls) == 2 and out.repaired
    assert "exp1.b1" in out.fallback
    assert out.resume.experience[0].bullets[0].text.startswith("Built a FastAPI service in Python")
    assert documents.validate_tailored(out.resume, make_master()) == []


def test_tailor_one_call_when_clean(conn, cfg):
    fake = FakeLLM(conn, cfg, [json.dumps(good_tailored())])
    t = documents.tailor(fake, make_job(), None, make_master())
    assert len(fake.calls) == 1 and t == tailored()


# ---- cover letter ----------------------------------------------------------


def letter(**update) -> CoverLetter:
    return CoverLetter.model_validate({**good_letter(), **update})


def cover_problems(lt: CoverLetter, contribution: str | None = None) -> list[str]:
    return documents.validate_cover(lt, make_research(), tailored(), make_master(), contribution)


def test_good_letter_passes():
    assert cover_problems(letter()) == []


def test_letter_word_count():
    assert any("words" in p for p in cover_problems(letter(body=["Short letter."])))
    long = letter(body=[PARA] * 5)
    assert any("words" in p for p in cover_problems(long))


def test_letter_bad_source_url():
    lt = letter(facts_used=[{"claim": "x", "source_url": "https://elsewhere.example/post"}])
    assert any("elsewhere.example" in p for p in cover_problems(lt))
    lt = letter(facts_used=[{"claim": "repo", "source_url": "https://github.com/acme/fleet-api"}])
    assert cover_problems(lt) == []


def test_letter_new_number():
    body = good_letter()["body"]
    body[-1] = "At Acme Corp I cut costs by 45% across services."
    assert any("45%" in p for p in cover_problems(letter(body=body)))


def test_letter_contribution_rules():
    pr = "https://github.com/acme/fleet-api/pull/12"
    body = good_letter()["body"]
    body[-1] = f"I also opened a pull request {pr} that fixed flaky tests."
    assert any("contribution" in p for p in cover_problems(letter(body=body)))
    assert cover_problems(letter(body=body), contribution=pr) == []
    assert any("PR other" in p for p in cover_problems(letter(body=body),
                                                       contribution=pr.replace("12", "13")))


def test_letter_repair_and_drop_bad_facts(conn, cfg):
    bad = {**good_letter(), "body": ["Too short."]}
    fixed = {**good_letter(), "facts_used": [
        *good_letter()["facts_used"], {"claim": "made up", "source_url": "https://nope.example"}]}
    fake = FakeLLM(conn, cfg, [json.dumps(bad), json.dumps(fixed)])
    lt, warnings = documents.letter_validated(fake, make_job(), make_research(), tailored(),
                                              make_master())
    assert len(fake.calls) == 2 and "IT BROKE THESE RULES" in fake.calls[1]
    assert [f.source_url for f in lt.facts_used] == ["https://acme.example/about/"]
    assert len(warnings) == 1 and "nope.example" in warnings[0]


def test_cover_prompt_contents():
    prompt = documents.build_cover_prompt(make_job(), make_research(), tailored(), make_master())
    assert "listed here: none" in prompt
    assert '"url":"https://acme.example/blog"' in prompt and "Runs 300 services" in prompt
    assert "- Built a Python FastAPI service serving 2M" in prompt


# ---- rendering, zip, compile -----------------------------------------------


def _outcome() -> documents.TailorOutcome:
    return documents.TailorOutcome(resume=tailored(), fallback={"exp2.b1": "test reason"})


def test_render_files(tmp_path):
    paths = documents.render(tmp_path, make_job(), make_master(), _outcome(), letter(),
                             ["cover letter: example warning"])
    assert [p.name for p in paths] == ["resume.tex", "cover_letter.tex", "changes.md"]
    tex = (tmp_path / "resume.tex").read_text(encoding="utf-8")
    assert r"billing \& invoicing (R\&D\_team, 100\% coverage, \$0 \#1)" in tex
    for section in ("Summary", "Skills", "Experience", "Projects", "Education", "Certifications"):
        assert rf"\section*{{{section}}}" in tex
    assert r"\href{mailto:jane_doe@example.com}{jane\_doe@example.com}" in tex
    assert r"\href{https://github.com/janedoe}{github.com/janedoe}" in tex
    assert "2022-06 -- Present" in tex and r"\textbf{Backend:} Python, FastAPI, PostgreSQL" in tex
    assert tex.index("Software Engineer") < tex.index("Junior Developer")
    for text in (tex, (tmp_path / "cover_letter.tex").read_text(encoding="utf-8")):
        assert "(((" not in text and "((*" not in text and "((=" not in text
        assert text.count(r"\begin{") == text.count(r"\end{")
    letter_tex = (tmp_path / "cover_letter.tex").read_text(encoding="utf-8")
    assert "Dear Hiring Team," in letter_tex and "Sincerely," in letter_tex

    md = (tmp_path / "changes.md").read_text(encoding="utf-8")
    assert "| exp1.b1 | Built a FastAPI service in Python" in md
    assert "Built a Python FastAPI service serving 2M" in md and "| reworded |" in md
    assert "| unchanged |" in md and "fallback: test reason" in md
    assert "Dropped: exp1.b4, exp1.b5, exp1.b6" in md
    assert "example warning" in md and "https://acme.example/about/" in md
    assert "Master skills left out: SQL, Flask, Terraform" in md


def test_overleaf_zip(tmp_path):
    documents.render(tmp_path, make_job(), make_master(), _outcome(), letter())
    target = documents.make_overleaf_zip(tmp_path)
    with zipfile.ZipFile(target) as zf:
        assert sorted(zf.namelist()) == ["cover_letter.tex", "resume.tex"]


def test_parse_page_count():
    log = ("junk\nOutput written on resume.pdf (1 page, 34567 bytes).\n")
    assert documents.parse_page_count(log) == {"resume.pdf": 1}
    wrapped = "Output written on C:/runs/x/cover_le\ntter.pdf (2 pages, 1 bytes)."
    assert documents.parse_page_count(wrapped) == {"cover_letter.pdf": 2}
    assert documents.parse_page_count("no output") == {}


def test_compile_pdf_with_fake_latexmk(tmp_path, monkeypatch):
    documents.render(tmp_path, make_job(), make_master(), _outcome(), letter())
    monkeypatch.setattr(documents.shutil, "which", lambda name: "latexmk")
    calls = []

    def runner(cmd, **kwargs):
        calls.append((cmd, kwargs["cwd"]))
        stem = cmd[-1].removesuffix(".tex")
        (tmp_path / f"{stem}.log").write_text(
            f"Output written on {stem}.pdf (2 pages, 10 bytes).", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = documents.compile_pdf(tmp_path, runner=runner)
    assert [c[0][-1] for c in calls] == ["resume.tex", "cover_letter.tex"]
    assert calls[0][0][1:4] == ["-pdf", "-interaction=nonstopmode", "-halt-on-error"]
    assert res.pages == {"resume.pdf": 2, "cover_letter.pdf": 2}
    assert any("resume.pdf has 2 pages" in w for w in res.warnings)


def test_compile_pdf_without_latexmk(tmp_path, monkeypatch):
    monkeypatch.setattr(documents.shutil, "which", lambda name: None)
    assert documents.compile_pdf(tmp_path) is None


@pytest.mark.skipif(shutil.which("latexmk") is None, reason="latexmk not installed")
def test_real_compile(tmp_path):
    documents.render(tmp_path, make_job(), make_master(), _outcome(), letter())
    res = documents.compile_pdf(tmp_path)
    assert res is not None and not [w for w in res.warnings if "failed" in w]
    assert res.pages.get("resume.pdf") == 1 and (tmp_path / "resume.pdf").is_file()


# ---- pipeline and CLI ------------------------------------------------------


def test_run_docs_saves_artifacts_and_caches(conn, cfg):
    fake = FakeLLM(conn, cfg, [json.dumps(good_tailored()), json.dumps(good_letter())])
    result = documents.run_docs(conn, cfg, fake, SLUG)
    assert len(fake.calls) == 2
    job_id = conn.execute("SELECT id FROM jobs WHERE slug = ?", (SLUG,)).fetchone()[0]
    assert db.latest_artifact(conn, job_id, "resume", TailoredResume) == tailored()
    assert db.latest_artifact(conn, job_id, "cover_letter", CoverLetter) == result.letter
    assert all(p.is_file() for p in result.files)
    assert result.out_dir == cfg.paths.runs / SLUG

    again = documents.run_docs(conn, cfg, fake, SLUG)
    assert len(fake.calls) == 2 and again.letter == result.letter


def test_cli_docs(conn, cfg, capsys, monkeypatch):
    fake = FakeLLM(conn, cfg, [json.dumps(good_tailored()), json.dumps(good_letter())])
    monkeypatch.setattr(cli, "LLM", lambda c, k: fake)
    args = cli.build_parser().parse_args(["docs", SLUG, "--zip"])
    assert args.func is cli.cmd_docs
    assert cli.cmd_docs(cfg, args) == 0
    out = capsys.readouterr().out
    assert str(cfg.paths.runs / SLUG / "resume.tex") in out
    assert (cfg.paths.runs / SLUG / "overleaf.zip").is_file()

    bad = cli.build_parser().parse_args(["docs", SLUG, "--contribution", "https://x.example"])
    assert cli.cmd_docs(cfg, bad) == 1
    nojob = cli.build_parser().parse_args(["docs", "nope"])
    assert cli.cmd_docs(cfg, nojob) == 1
