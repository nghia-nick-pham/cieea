"""Command-line interface for CIEEA (argparse subcommands)."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import logging
import sqlite3
import sys
import webbrowser

from pathlib import Path

from pydantic import ValidationError

from cieea import analysis, apply, db, documents, inputs, networking
from cieea.config import Config, load_config
from cieea.llm import LLM, SYSTEM, LLMError
from cieea.research import pipeline
from cieea.research.http import Fetcher, PolicyError

TASKS = ("extract", "analyze", "write")


def _open(cfg: Config) -> sqlite3.Connection:
    conn = db.connect(cfg.paths.db)
    db.migrate(conn)
    return conn


def cmd_init_db(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    print(f"{cfg.paths.db}: user_version={db.schema_version(conn)}")
    return 0


def cmd_ask(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        print(LLM(conn, cfg).complete(args.task, args.prompt, args.system))
    except LLMError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


def cmd_usage(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    rows = conn.execute(
        """SELECT task, model, COUNT(*) AS calls, SUM(cache_hit) AS hits,
                  COALESCE(SUM(input_tokens), 0) AS tin, COALESCE(SUM(output_tokens), 0) AS tout,
                  COALESCE(SUM(duration_ms), 0) AS ms
           FROM usage GROUP BY task, model ORDER BY task, model"""
    ).fetchall()
    header = ("task", "model", "calls", "cache_hits", "input_tok", "output_tok", "time_s")
    table = [tuple(str(x) for x in (r["task"], r["model"], r["calls"], r["hits"], r["tin"],
                                    r["tout"], f"{r['ms'] / 1000:.1f}")) for r in rows]
    totals = [sum(int(r[k]) for r in rows) for k in ("calls", "hits", "tin", "tout")]
    table.append(("TOTAL", "", *(str(t) for t in totals),
                  f"{sum(r['ms'] for r in rows) / 1000:.1f}"))
    widths = [max(len(row[i]) for row in [header, *table]) for i in range(len(header))]
    for row in [header, *table]:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())
    return 0


def _master_path(cfg: Config, args: argparse.Namespace) -> Path:
    return Path(args.out) if getattr(args, "out", None) else cfg.root / "data" / "master_resume.yaml"


def _report(problems: list[str]) -> int:
    for problem in problems:
        print(f"problem: {problem}", file=sys.stderr)
    return 1 if problems else 0


def cmd_import_resume(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    out = _master_path(cfg, args)
    try:
        master = inputs.import_resume(LLM(conn, cfg), args.tex, out, force=args.force)
    except (FileExistsError, ValueError, LLMError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(f"wrote {out}; review and edit it by hand")
    return _report(inputs.validate_master(master))


def cmd_validate_resume(cfg: Config, args: argparse.Namespace) -> int:
    path = Path(args.path) if args.path else cfg.root / "data" / "master_resume.yaml"
    try:
        master = inputs.load_master(path)
    except (OSError, ValidationError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    problems = inputs.validate_master(master)
    if not problems:
        print(f"{path}: OK ({len(master.all_bullets())} bullets)")
    return _report(problems)


def cmd_add_job(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        slug = inputs.add_job(conn, LLM(conn, cfg), args.path, url=args.url)
    except (OSError, ValueError, LLMError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(slug)
    return 0


def cmd_show_job(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        posting = inputs.get_job(conn, args.slug)
    except KeyError as err:
        print(f"error: {err.args[0]}", file=sys.stderr)
        return 1
    out = cfg.paths.runs / args.slug / "job.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(inputs.render_job_md(posting), encoding="utf-8")
    print(out)
    return 0


def cmd_find_orgs(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        found = pipeline.find_org_candidates(conn, Fetcher(conn, cfg), args.slug, args.site)
    except (KeyError, PolicyError) as err:
        print(f"error: {err.args[0]}", file=sys.stderr)
        return 1
    if not found:
        print("no GitHub org candidates found")
    for c in found:
        repos = "?" if c.public_repos is None else str(c.public_repos)
        print(f"{c.login}\t{c.source}\t{c.type or '?'}\trepos={repos}\t"
              f"{c.description or ''}\t{c.html_url}")
    print("confirm with: cieea research <slug> --site <url> --org <login> [--org ...]")
    return 0


def cmd_research(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        pipeline.run_research(conn, LLM(conn, cfg), Fetcher(conn, cfg), args.slug, args.site,
                              args.org, use_llm=not args.no_llm)
    except (KeyError, LLMError, PolicyError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(cfg.paths.runs / args.slug / "research.md")
    return 0


def cmd_gaps(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    llm = None if args.no_llm else LLM(conn, cfg)
    try:
        analysis.run_gaps(conn, cfg, llm, args.slug, use_llm=not args.no_llm)
    except (KeyError, OSError, ValidationError, LLMError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(cfg.paths.runs / args.slug / "gaps.md")
    return 0


def cmd_docs(cfg: Config, args: argparse.Namespace) -> int:
    if args.contribution and not documents.PR_URL.fullmatch(args.contribution):
        print("error: --contribution must be a GitHub pull request URL "
              "(https://github.com/<owner>/<repo>/pull/<n>)", file=sys.stderr)
        return 1
    conn = _open(cfg)
    try:
        result = documents.run_docs(conn, cfg, LLM(conn, cfg), args.slug,
                                    contribution=args.contribution)
    except (KeyError, OSError, ValidationError, LLMError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    for path in result.files:
        print(path)
    if args.compile:
        compiled = documents.compile_pdf(result.out_dir)
        if compiled is None:
            print("warning: latexmk not found; use --zip and Overleaf", file=sys.stderr)
        else:
            for name, pages in compiled.pages.items():
                print(f"{result.out_dir / name} ({pages} page{'s' if pages != 1 else ''})")
            for warning in compiled.warnings:
                print(f"warning: {warning}", file=sys.stderr)
    if args.zip:
        print(documents.make_overleaf_zip(result.out_dir))
    return 0


def cmd_packet(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    questions = None
    try:
        if args.questions:
            questions = Path(args.questions).read_text(encoding="utf-8").splitlines()
        llm = LLM(conn, cfg) if questions else None
        path = apply.build_packet(conn, cfg, args.slug, llm, questions)
    except (KeyError, OSError, ValidationError, LLMError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(path)
    return 0


def cmd_open(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        url = inputs.get_job(conn, args.slug).url
    except KeyError as err:
        print(f"error: {err.args[0]}", file=sys.stderr)
        return 1
    if not url:
        print(f"error: no posting URL stored for {args.slug}", file=sys.stderr)
        return 1
    webbrowser.open(url)
    print(url)
    return 0


def cmd_applied(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        app = apply.record_application(conn, args.slug, args.channel, args.date)
    except (KeyError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(f"recorded {app.slug} via {app.channel} on {app.applied_on}; "
          f"follow up on {app.follow_up_on}")
    return 0


TRACKER_COLUMNS = ("slug", "company", "title", "channel", "applied_on", "status",
                   "follow_up_on", "resume_version")


def _print_table(apps: list[apply.Application]) -> None:
    table = [tuple("" if getattr(a, c) is None else str(getattr(a, c)) for c in TRACKER_COLUMNS)
             for a in apps]
    widths = [max(len(row[i]) for row in [TRACKER_COLUMNS, *table])
              for i in range(len(TRACKER_COLUMNS))]
    for row in [TRACKER_COLUMNS, *table]:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())


def cmd_tracker(cfg: Config, args: argparse.Namespace) -> int:
    apps = apply.list_applications(_open(cfg), args.status)
    if args.csv:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow([*TRACKER_COLUMNS, "notes"])
        for a in apps:
            writer.writerow([getattr(a, c) for c in (*TRACKER_COLUMNS, "notes")])
    else:
        _print_table(apps)
    return 0


def cmd_followups(cfg: Config, args: argparse.Namespace) -> int:
    apps = apply.due_followups(_open(cfg))
    if not apps:
        print("no follow-ups due")
    else:
        _print_table(apps)
    return 0


def cmd_contacts(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    llm = None if args.no_llm else LLM(conn, cfg)
    try:
        path = networking.run_contacts(conn, cfg, llm, Fetcher(conn, cfg), args.slug)
    except (KeyError, LLMError, PolicyError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(path)
    return 0


def cmd_contacted(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    try:
        c = networking.update_contact(conn, args.id, args.status)
    except (KeyError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(f"contact {c.id}: {c.status}" + (f"; next action on {c.next_action_on}"
                                           if c.next_action_on else ""))
    return 0


OUTREACH_COLUMNS = ("id", "slug", "category", "who", "status", "next_action_on")


def cmd_outreach(cfg: Config, args: argparse.Namespace) -> int:
    conn = _open(cfg)
    due = networking.due_outreach(conn)
    if not due:
        print("no outreach due")
        return 0
    slugs = dict(conn.execute("SELECT id, slug FROM jobs").fetchall())
    table = [(str(c.id), slugs.get(c.job_id, ""), c.category, c.who, c.status,
              c.next_action_on or "") for c in due]
    widths = [max(len(row[i]) for row in [OUTREACH_COLUMNS, *table])
              for i in range(len(OUTREACH_COLUMNS))]
    for row in [OUTREACH_COLUMNS, *table]:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cieea", description=__doc__)
    parser.add_argument("--config", help="path to config.yaml (default: ./config.yaml or example)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create or migrate the SQLite database").set_defaults(
        func=cmd_init_db)

    ask = sub.add_parser("ask", help="send one prompt to Claude (cached)")
    ask.add_argument("--task", choices=TASKS, required=True)
    ask.add_argument("--system", default=SYSTEM)
    ask.add_argument("prompt")
    ask.set_defaults(func=cmd_ask)

    sub.add_parser("usage", help="show calls, cache hits and tokens").set_defaults(
        func=cmd_usage)

    imp = sub.add_parser("import-resume", help="convert a .tex resume to master_resume.yaml")
    imp.add_argument("tex")
    imp.add_argument("--out", help="output YAML (default: data/master_resume.yaml)")
    imp.add_argument("--force", action="store_true", help="overwrite an existing file")
    imp.set_defaults(func=cmd_import_resume)

    val = sub.add_parser("validate-resume", help="check ids, bullets and dates in the master YAML")
    val.add_argument("path", nargs="?", help="YAML path (default: data/master_resume.yaml)")
    val.set_defaults(func=cmd_validate_resume)

    add = sub.add_parser("add-job", help="parse a pasted job posting text file")
    add.add_argument("path")
    add.add_argument("--url", help="posting URL (stored, not fetched)")
    add.set_defaults(func=cmd_add_job)

    show = sub.add_parser("show-job", help="write runs/<slug>/job.md for review")
    show.add_argument("slug")
    show.set_defaults(func=cmd_show_job)

    find = sub.add_parser("find-orgs", help="list GitHub org candidates for a job's company")
    find.add_argument("slug")
    find.add_argument("--site", required=True, help="company website URL")
    find.set_defaults(func=cmd_find_orgs)

    res = sub.add_parser("research", help="company profile, repo evidence, alignment")
    res.add_argument("slug")
    res.add_argument("--site", required=True, help="company website URL")
    res.add_argument("--org", action="append", default=[], help="confirmed GitHub org (repeatable)")
    res.add_argument("--no-llm", action="store_true", help="deterministic report only (0 tokens)")
    res.set_defaults(func=cmd_research)

    gaps = sub.add_parser("gaps", help="score the master resume against a job; gaps.md")
    gaps.add_argument("slug")
    gaps.add_argument("--no-llm", action="store_true", help="deterministic statuses only (0 tokens)")
    gaps.set_defaults(func=cmd_gaps)

    docs = sub.add_parser("docs", help="tailored resume.tex, cover_letter.tex and changes.md")
    docs.add_argument("slug")
    docs.add_argument("--compile", action="store_true", help="build PDFs with latexmk if present")
    docs.add_argument("--zip", action="store_true", help="write overleaf.zip")
    docs.add_argument("--contribution", help="URL of a real pull request you made (not fetched)")
    docs.set_defaults(func=cmd_docs)

    pkt = sub.add_parser("packet", help="runs/<slug>/packet.md, renamed PDFs, keyword check")
    pkt.add_argument("slug")
    pkt.add_argument("--questions", help="text file, one screening question per line (1 call)")
    pkt.set_defaults(func=cmd_packet)

    opn = sub.add_parser("open", help="open the posting URL in your browser")
    opn.add_argument("slug")
    opn.set_defaults(func=cmd_open)

    app = sub.add_parser("applied", help="record that you applied (by hand)")
    app.add_argument("slug")
    app.add_argument("--channel", required=True, choices=apply.CHANNELS)
    app.add_argument("--date", type=dt.date.fromisoformat, help="YYYY-MM-DD (default: today)")
    app.set_defaults(func=cmd_applied)

    trk = sub.add_parser("tracker", help="list tracked applications")
    trk.add_argument("--status", choices=apply.STATUSES)
    trk.add_argument("--csv", action="store_true", help="write CSV to stdout")
    trk.set_defaults(func=cmd_tracker)

    sub.add_parser("followups", help="applications due for a follow-up").set_defaults(
        func=cmd_followups)

    con = sub.add_parser("contacts", help="ranked people to contact + draft notes; contacts.md")
    con.add_argument("slug")
    con.add_argument("--no-llm", action="store_true", help="links only, no notes (0 tokens)")
    con.set_defaults(func=cmd_contacts)

    ctd = sub.add_parser("contacted", help="update a contact's status (you send messages yourself)")
    ctd.add_argument("id", type=int)
    ctd.add_argument("--status", required=True, choices=networking.STATUSES)
    ctd.set_defaults(func=cmd_contacted)

    sub.add_parser("outreach", help="contacts whose next action is due").set_defaults(
        func=cmd_outreach)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``cieea`` console script."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    return args.func(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
