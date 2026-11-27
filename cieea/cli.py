"""Command-line interface: cieea init-db | ask | usage."""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys

from cieea import db
from cieea.config import Config, load_config
from cieea.llm import LLM, SYSTEM, LLMError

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
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``cieea`` console script."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    return args.func(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
