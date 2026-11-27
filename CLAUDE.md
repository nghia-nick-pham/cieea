# CIEEA - Career Intelligence & Engineering Evidence Agent

## Stack
Python 3.11+, stdlib sqlite3, requests, beautifulsoup4, jinja2, pydantic v2, pyyaml, pytest.
No other runtime dependencies without asking me first.

## Architecture rules
- Deterministic first: parsing, matching, scoring and rendering are plain Python.
  The LLM is used only for extraction from messy text, judgment and writing.
- All LLM calls go through cieea.llm.LLM. Never call claude, requests to model APIs,
  or subprocess for models anywhere else.
- All HTTP goes through cieea.research.http.Fetcher (cached in SQLite).
- Each pipeline step reads its inputs from SQLite and saves its output with
  db.save_artifact(job_id, kind, model). Steps must be re-runnable independently.
- Data contracts live in cieea/schemas.py (pydantic). Validate every LLM JSON reply.

## Honesty rules (product requirement)
- Never generate resume content that is not supported by master_resume.yaml.
- Every tailored bullet carries source_id of a master bullet; validation rejects others.

## Policy rules
- Do not scrape LinkedIn, Facebook or Indeed. Use text the user pastes into files.
- Never auto-submit applications or send messages. Generate drafts only.
- Respect robots.txt and rate limits; identify with the configured User-Agent.

## Code style
- Type hints, small functions, docstrings on public functions, no print in library
  code except via logging. CLI uses argparse.
- Tests must run offline: use tests/fakes.py (FakeLLM, fixture HTTP). Never call
  real claude or the network in tests.

## Working agreement
- Implement ONLY the phase I ask for. Do not create modules for later phases.
- Show a short plan first. Keep diffs minimal. Run pytest -q before finishing.
