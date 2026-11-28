"""Phase 3 tests: coverage scoring, pre-status, bonus terms, validation, verdicts. Offline only."""

from __future__ import annotations

import argparse
import json

import pytest

from cieea import analysis, cli, db, inputs
from cieea.config import Config, GithubConfig, LLMConfig, PathsConfig, WebConfig
from cieea.schemas import (
    Bullet, GapItem, GapReport, JobPosting, MasterResume, Requirement, ResearchReport,
    RepoEvidence, ResumeEntry, CompanyProfile,
)
from fakes import FakeLLM

SLUG = "acme-backend-engineer"

R_PY = "Python backend services"
R_PG = "Strong PostgreSQL"
R_K8S = "Kubernetes experience"
R_KAFKA = "Kafka is a plus"
R_SOFT = "Great communication"


def make_job() -> JobPosting:
    return JobPosting(
        title="Backend Engineer", company="Acme",
        summary="Acme Certified Engineer is a plus.",
        requirements=[
            Requirement(text=R_PY, kind="skill", keywords=["Python", "FastAPI"]),
            Requirement(text=R_PG, kind="skill", keywords=["postgres"]),
            Requirement(text=R_K8S, kind="skill", keywords=["Kubernetes"]),
            Requirement(text=R_KAFKA, kind="skill", must_have=False, keywords=["Kafka"]),
            Requirement(text=R_SOFT, kind="soft"),
        ],
        tech_stack=["Python", "FastAPI", "PostgreSQL", "Kubernetes", "Docker"],
    )


def make_master() -> MasterResume:
    return MasterResume(
        name="Jane Doe",
        skills={"Languages": ["Python", "SQL"], "Databases": ["PostgreSQL"],
                "Infra": ["Docker", "Terraform"]},
        experience=[ResumeEntry(id="exp1", title="Engineer", org="Old Co", bullets=[
            Bullet(id="exp1.b1", text="Built a FastAPI service in Python handling 2M requests/day.",
                   skills=["Python", "FastAPI"]),
            Bullet(id="exp1.b2", text="Containerised services with Docker.", skills=["Docker"]),
            Bullet(id="exp1.b3", text="Mentored two interns and wrote Terraform modules."),
        ])],
    )


def repo(name: str, techs: list[str]) -> RepoEvidence:
    return RepoEvidence(full_name=f"acme/{name}", url=f"https://github.com/acme/{name}",
                        techs=techs)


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
    inputs.save_master(make_master(), cfg.root / "data" / "master_resume.yaml")
    yield c
    c.close()


def llm_reply() -> str:
    return json.dumps({
        "items": [
            {"requirement": R_PY, "status": "strong", "resume_evidence": ["exp1.b1", "exp9.b9"],
             "action": "reword", "detail": "shown", "priority": 3},
            {"requirement": R_PG.upper(), "status": "partial", "resume_evidence": [],
             "action": "reword", "detail": "skills only", "priority": 2},
            {"requirement": R_K8S, "status": "missing", "action": "learn", "priority": 1},
            {"requirement": R_KAFKA, "status": "missing", "action": "contribute_oss",
             "priority": 2},
            {"requirement": R_SOFT, "status": "strong", "resume_evidence": ["fake.b1"],
             "action": "reword", "priority": 3},
            {"requirement": "Invented requirement", "status": "strong", "action": "reword"},
        ],
        "suggested_certifications": [
            {"name": "Certified Kubernetes Application Developer (CKAD)", "why": "k8s gap"},
            {"name": "Made Up Cert", "why": "no"},
            {"name": "Acme Certified Engineer", "why": "named in posting"},
        ],
        "keywords_to_surface": ["Python", "postgres", "Kubernetes"],
    })


# ---- coverage --------------------------------------------------------------


def test_score_weights_and_determinism():
    job, master = make_job(), make_master()
    cov = analysis.coverage(job, master)
    # Python, FastAPI, PostgreSQL, Kubernetes, Docker weigh 2; Kafka (nice only) weighs 1.
    # Matched: Python, FastAPI, PostgreSQL, Docker = 8 of 11.
    assert cov.score == round(100 * 8 / 11) == 73
    assert cov.missing_terms == ["Kubernetes", "Kafka"]
    assert analysis.coverage(job, master).score == cov.score
    assert analysis.coverage(job, master) == cov


def test_partial_vs_strong_vs_missing():
    cov = analysis.coverage(make_job(), make_master())
    by = {i.requirement: i for i in cov.items}
    assert by[R_PY].status == "strong" and by[R_PY].resume_evidence == ["exp1.b1"]
    assert by[R_PG].status == "partial" and by[R_PG].resume_evidence == []  # skills list only
    assert by[R_K8S].status == "missing" and by[R_K8S].action == "add_project"
    assert by[R_K8S].priority == 1
    assert by[R_SOFT].status == "partial" and "review manually" in by[R_SOFT].detail
    assert by[R_PG].action == "reword"


def test_bullet_skill_tag_and_related_term_are_partial():
    master = make_master()
    tagged = analysis.classify_requirement(
        Requirement(text="Containers", keywords=["Docker"]), master)
    assert tagged.status == "strong"  # 'Docker' is in exp1.b2's text
    master.experience[0].bullets[1].text = "Containerised services."
    tagged = analysis.classify_requirement(
        Requirement(text="Containers", keywords=["Docker"]), master)
    assert tagged.status == "partial" and tagged.resume_evidence == ["exp1.b2"]
    related = analysis.classify_requirement(
        Requirement(text="Infrastructure as code with Terraform", keywords=["IaC"]), master)
    assert related.status == "partial" and related.resume_evidence == ["exp1.b3"]


def test_bonus_terms():
    research = ResearchReport(company=CompanyProfile(name="Acme"), repos=[
        repo("a", ["Terraform", "Docker", "Redis", "SQL"]),
        repo("b", ["terraform", "Docker", "Redis", "SQL"]),
        repo("c", ["Terraform", "Docker", "Redis"]),
    ])
    # Docker: job lists it. Redis: candidate lacks it. SQL: only 2 repos.
    assert analysis.bonus_terms(research, make_master(), make_job()) == ["Terraform"]
    assert analysis.bonus_terms(None, make_master(), make_job()) == []


def test_certs_yaml_packaged():
    certs = analysis.load_certs()
    assert "HashiCorp Certified: Terraform Associate" in certs["Terraform"]
    assert "CompTIA Security+" in certs["Security"]


# ---- validation ------------------------------------------------------------


def test_validate_filters_bad_ids_certs_and_keywords():
    from cieea.schemas import GapJudgment

    job, master = make_job(), make_master()
    cov = analysis.coverage(job, master)
    raw = GapJudgment.model_validate_json(llm_reply())
    clean, warnings = analysis.validate_items(raw, master, analysis.load_certs(), job, cov)

    assert [i.requirement for i in clean.items] == [r.text for r in job.requirements]
    by = {i.requirement: i for i in clean.items}
    assert by[R_PY].resume_evidence == ["exp1.b1"]
    assert by[R_SOFT].status == "partial" and by[R_SOFT].resume_evidence == []
    assert by[R_KAFKA].must_have is False  # taken from the job, not the reply
    assert [c.name for c in clean.suggested_certifications] == [
        "Certified Kubernetes Application Developer (CKAD)", "Acme Certified Engineer"]
    assert clean.keywords_to_surface == ["Python", "PostgreSQL"]
    text = "\n".join(warnings)
    for needle in ("exp9.b9", "fake.b1", "Invented requirement", "Made Up Cert", "Kubernetes"):
        assert needle in text


def test_missing_items_fall_back_to_pre_status():
    from cieea.schemas import GapJudgment

    job, master = make_job(), make_master()
    cov = analysis.coverage(job, master)
    clean, warnings = analysis.validate_items(GapJudgment(), master, {}, job, cov)
    assert clean.items == cov.items and len(warnings) == len(job.requirements)


# ---- verdict ---------------------------------------------------------------


def _item(req: str, status: str, action: str = "reword") -> GapItem:
    return GapItem(requirement=req, status=status, action=action)


def _job(*reqs: Requirement) -> JobPosting:
    return JobPosting(title="X", requirements=list(reqs))


def test_verdict_rewrite_only():
    job = _job(Requirement(text="a"), Requirement(text="b"),
               Requirement(text="c", must_have=False))
    items = [_item("a", "strong"), _item("b", "partial"), _item("c", "missing", "add_project")]
    assert analysis.decide_verdict(items, job)[0] == "rewrite_only"


def test_verdict_rewrite_plus_evidence_for_missing_must():
    job = _job(Requirement(text="a"), Requirement(text="b"))
    items = [_item("a", "strong"), _item("b", "missing", "learn")]
    verdict, reason = analysis.decide_verdict(items, job)
    assert verdict == "rewrite_plus_evidence" and "b" in reason


def test_verdict_rewrite_plus_evidence_for_project_action():
    job = _job(Requirement(text="a"))
    assert analysis.decide_verdict([_item("a", "partial", "contribute_oss")], job)[0] == \
        "rewrite_plus_evidence"


def test_verdict_certify_for_three_missing_musts():
    job = _job(*(Requirement(text=t) for t in "abc"))
    items = [_item(t, "missing", "add_project") for t in "abc"]
    assert analysis.decide_verdict(items, job)[0] == "certify_or_upskill_first"


def test_verdict_certify_for_required_certification():
    job = _job(Requirement(text="AWS cert", kind="certification"), Requirement(text="b"))
    # the item claims nice-to-have/other; the job is the source of truth
    items = [GapItem(requirement="AWS cert", must_have=False, status="missing",
                     action="certification"), _item("b", "strong")]
    verdict, reason = analysis.decide_verdict(items, job)
    assert verdict == "certify_or_upskill_first" and "certification" in reason


# ---- pipeline, rendering, CLI ----------------------------------------------


def test_run_gaps_llm_and_cache(conn, cfg):
    fake = FakeLLM(conn, cfg, [llm_reply()])
    report = analysis.run_gaps(conn, cfg, fake, SLUG)
    assert len(fake.calls) == 1
    prompt = fake.calls[0]
    assert "exp1.b1: Built a FastAPI" in prompt
    assert "exp1.b2" not in prompt and "exp1.b3" not in prompt  # only cited bullets sent
    assert report.verdict == "rewrite_plus_evidence"  # Kubernetes must-have missing
    assert report.match_score == 73

    again = analysis.run_gaps(conn, cfg, fake, SLUG)
    assert len(fake.calls) == 1 and again == report
    job_id = conn.execute("SELECT id FROM jobs WHERE slug = ?", (SLUG,)).fetchone()[0]
    assert db.latest_artifact(conn, job_id, "gaps", GapReport) == report


def test_run_gaps_no_llm_same_score(conn, cfg):
    report = analysis.run_gaps(conn, cfg, None, SLUG, use_llm=False)
    assert report.match_score == 73
    actions = {i.requirement: i.action for i in report.items}
    assert actions[R_PG] == "reword" and actions[R_K8S] == "add_project"
    assert report.verdict == "rewrite_plus_evidence"
    assert report.keywords_to_surface == ["Python", "FastAPI", "PostgreSQL", "Docker"]


def test_render_gaps_md_sorted_by_priority():
    cov = analysis.coverage(make_job(), make_master())
    verdict, reason = analysis.decide_verdict(cov.items, make_job())
    md = analysis.render_gaps_md(GapReport(match_score=cov.score, items=cov.items,
                                           verdict=verdict, verdict_reason=reason),
                                 title="Backend Engineer - Acme")
    assert "**Match score:** 73/100" in md and "| Requirement | Must |" in md
    actions = md.split("## Actions by priority")[1]
    assert actions.index(R_K8S) < actions.index(R_PG) < actions.index(R_PY)


def test_cli_gaps_no_llm(conn, cfg, capsys):
    args = cli.build_parser().parse_args(["gaps", SLUG, "--no-llm"])
    assert args.func is cli.cmd_gaps
    assert cli.cmd_gaps(cfg, args) == 0
    out = cfg.paths.runs / SLUG / "gaps.md"
    assert str(out) in capsys.readouterr().out
    assert "rewrite_plus_evidence" in out.read_text(encoding="utf-8")
    assert cli.cmd_gaps(cfg, argparse.Namespace(slug="nope", no_llm=True)) == 1
