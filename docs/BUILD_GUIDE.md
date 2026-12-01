

# CIEEA Implementation Guide — Phase-by-Phase Specs & Claude Code Prompts

Nov 27, 2026 · @Nick

## How to use this guide

You build CIEEA in 7 phases (0 to 6). Each phase has a spec, acceptance checks, and one prompt to paste into Claude Code in VS Code. Finish, test and commit one phase before opening the next.

**Architecture.** Python does every deterministic step: crawling, GitHub parsing, keyword matching, scoring, rendering. The GitHub REST API supplies repo evidence. SQLite caches every HTTP response and every model answer, so a re-run costs zero tokens. Claude Code is called headless (`claude -p`) only for judgment and writing. Jinja2 renders `.tex` files you upload to Overleaf.

**Two kinds of Claude use, one Pro budget.** You use Claude Code in VS Code to *build* the tool (dev time). The finished tool calls `claude -p` to *run* (run time). Both count against the same Pro limits, so the prompts below stay short and lean on `CLAUDE.md` for shared rules.

&#91;embedded content: CIEEA pipeline · 6 steps over SQLite and Claude Code\]

Steps run in order, but each one reads its inputs from SQLite, so you can re-run any step alone after editing its inputs.

### One-time setup

1. Install Python 3.11+, Git, VS Code, the Python extension and the Claude Code extension.
2. Sign in to Claude Code with your Pro account. In a terminal, `echo $ANTHROPIC_API_KEY` must print nothing; otherwise Claude Code bills that API key instead of your plan. Run `/status` inside Claude Code to confirm subscription login.
3. Create a GitHub fine-grained personal access token with read-only access to public repositories. Put it in `.env` as `GITHUB_TOKEN=...` (60 requests/hour without it, 5,000 with it).
4. Optional: a local TeX distribution (TeX Live or MiKTeX) if you want PDFs without Overleaf.
5. Create the repo: `mkdir cieea && cd cieea && git init &&` `python -m venv .venv`, then activate the venv `.venv\Scripts\activate` in (DOS-CMD) and open the folder in VS Code.

### Workflow for each phase

1. Start a fresh Claude Code conversation (`/clear`) so old context does not eat tokens.
2. **Switch to Plan mode** (Shift+Tab in the terminal, or the mode picker in the VS Code panel) and paste the phase prompt.
3. Read the plan. Correct it if it drifts outside the phase, then let it implement.
4. Run the acceptance checks yourself, including `pytest -q`.
5. Commit and tag: `git commit -am "phase N" && git tag phase-N`.

If a phase goes wrong, `git reset --hard phase-(N-1)` and retry with a corrected prompt rather than patching in a long conversation.

## Project structure and CLAUDE.md

The repo ends up with one module per pipeline step, and every step writes its result to SQLite. Each phase adds only its own row of this tree.

```text
cieea/
├── CLAUDE.md                  # shared rules Claude Code reads every session
├── pyproject.toml
├── config.example.yaml        # copy to config.yaml (git-ignored)
├── .env                       # GITHUB_TOKEN (git-ignored)
├── data/                      # your inputs (git-ignored)
│   ├── master_resume.yaml
│   └── jobs/<slug>.txt
├── runs/<job-slug>/           # generated .md / .tex outputs (git-ignored)
├── cieea/
│   ├── cli.py                 # Phase 0  argparse subcommands
│   ├── config.py              # Phase 0
│   ├── db.py                  # Phase 0  SQLite schema + helpers
│   ├── llm.py                 # Phase 0  claude -p wrapper, cache, usage log
│   ├── schemas.py             # grows each phase (pydantic models)
│   ├── prompts.py             # grows each phase
│   ├── inputs.py              # Phase 1
│   ├── research/
│   │   ├── http.py            # Phase 2  cached, robots-aware fetcher
│   │   ├── web.py             # Phase 2
│   │   ├── github.py          # Phase 2
│   │   ├── techdetect.py      # Phase 2  keyword taxonomy
│   │   └── social.py          # Phase 2  pasted LinkedIn/Facebook text
│   ├── analysis.py            # Phase 3
│   ├── documents.py           # Phase 4
│   ├── templates/             # Phase 4  resume.tex.j2, cover_letter.tex.j2
│   ├── apply.py               # Phase 5
│   └── networking.py          # Phase 6
└── tests/
    ├── fakes.py               # FakeLLM + recorded HTTP fixtures
    └── test_phase*.py
```

### CLAUDE.md (create this file before Phase 0)

Putting shared rules here means every phase prompt can stay short, which saves tokens on every build session.

```markdown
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
```

### Token-saving rules baked into the design

| Rule | Where it lives | Saving |
| --- | --- | --- |
| Deterministic work in Python, LLM only for judgment/writing | every phase | most steps cost 0 tokens |
| SQLite `llm_cache` keyed by SHA-256 of model + system + prompt | `llm.py` | re-runs cost 0 tokens |
| Short custom `--system-prompt`, `--tools ""`, `--strict-mcp-config`, `--setting-sources ""` | `llm.py` | removes Claude Code's large default context and tool loop |
| `--model` per task: smaller model for extraction, larger for writing | `config.yaml` | cheaper extraction calls |
| Condense inputs before prompting (top repos, summaries, truncation caps) | Phases 2-4 | smaller prompts |
| About 6 Claude calls per job; `.tex` import runs once ever | pipeline | predictable budget |
| `usage` table + `cieea usage` command | `db.py`, `cli.py` | you can see where tokens go |

## Phase 0 - Foundation

Phase 0 delivers a working CLI, a versioned SQLite database and a single cached gateway to Claude; no career features yet.

### Files

- `pyproject.toml`: package `cieea`, console script `cieea = cieea.cli:main`, deps from CLAUDE.md, `pytest` as dev extra.
- `config.example.yaml` and `cieea/config.py`: load `config.yaml` (fallback to the example), read secrets only from environment / `.env`.
- `cieea/db.py`: connection, migrations, small helpers.
- `cieea/llm.py`: the only place that calls Claude.
- `cieea/cli.py`: `init-db`, `ask`, `usage`.
- `tests/fakes.py`, `tests/test_phase0.py`.

### config.example.yaml

```yaml
llm:
  mode: claude_code          # claude_code | manual (copy/paste into any chat app)
  timeout_s: 300
  max_prompt_chars: 60000    # hard stop against accidental token burns
  models:                    # Claude Code model aliases per task
    extract: haiku
    analyze: sonnet
    write: sonnet
github:
  token_env: GITHUB_TOKEN
web:
  user_agent: "CIEEA/0.1 (personal job research; contact: you@example.com)"
  delay_s: 1.0
paths:
  db: cieea.db
  runs: runs
```

### db.py: schema and versioning

Use `PRAGMA user_version` with an ordered list of migrations. Phase 0 adds migration 1; later phases append their own migration instead of editing this one.

```sql
-- migration 1 (Phase 0)
CREATE TABLE jobs (
  id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL,
  title TEXT, company TEXT, url TEXT,
  status TEXT DEFAULT 'new', created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE artifacts (               -- every step's JSON output
  id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id),
  kind TEXT NOT NULL,                  -- 'job', 'research', 'gaps', 'resume', ...
  version INTEGER NOT NULL, data TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(job_id, kind, version));
CREATE TABLE llm_cache (
  key TEXT PRIMARY KEY,                -- sha256(model|system|prompt)
  model TEXT, response TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE usage (
  id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  task TEXT, model TEXT, cache_hit INTEGER,
  input_tokens INTEGER, output_tokens INTEGER, duration_ms INTEGER, prompt_chars INTEGER);
```

Helpers: `connect(path)`, `migrate(conn)`, `upsert_job(...) -> id`, `save_artifact(job_id, kind, model) -> version`, `latest_artifact(job_id, kind, schema)`. Enable `PRAGMA foreign_keys=ON` and WAL mode.

### llm.py: the Claude Code gateway

```python
class LLM:
    def __init__(self, conn, cfg, runner=subprocess.run): ...
    def complete(self, task: str, prompt: str, system: str = SYSTEM) -> str: ...
    def structured(self, task: str, prompt: str, schema: type[T]) -> T: ...
```

1. Pick the model from `cfg.llm.models[task]`. Refuse prompts longer than `max_prompt_chars`.
2. Compute `key = sha256(model | system | prompt)`. On a cache hit, log a usage row with `cache_hit=1` and return.
3. Otherwise run this command, passing the prompt on **stdin** (not argv: long prompts break argv limits):

```text
claude -p --output-format json --model <alias>
       --system-prompt "<short system prompt>"
       --tools "" --strict-mcp-config --no-session-persistence
```

4. Run it with `cwd` set to an empty directory (for example `~/.cache/cieea/claude-cwd`). Otherwise Claude Code loads your project's `CLAUDE.md` into every run-time call and wastes tokens.
5. Copy `os.environ` without `ANTHROPIC_API_KEY`, so the call always uses your Pro login.
6. Parse stdout JSON: use `result`; if `is_error` is true, raise `LLMError`. Record `usage.input_tokens`, `output_tokens` and `duration_ms` when present.
7. `structured()` appends the pydantic JSON schema and "return only JSON", extracts the first JSON object (strip \`\`\` fences), validates, and retries once with the validation error. Only valid answers are cached.
8. `mode: manual` writes the prompt to `runs/_manual/prompt_NNN.md`, waits for you to paste the reply into `answer_NNN.md`, and continues. Use it when your Pro limit is reached or to try ChatGPT free.

Flags change between Claude Code versions. Run `claude --help` once and adjust if any flag is rejected.

### Acceptance checks

- [ ] `pip install -e ".[dev]"` then `cieea init-db` creates `cieea.db` with `user_version = 1`; running it twice is harmless.
- [ ] `cieea ask --task extract "Reply with the word OK"` prints OK; running it again prints OK instantly and `cieea usage` shows one cache hit.
- [ ] `cieea usage` prints calls, cache hits and tokens grouped by task and model.
- [ ] `pytest -q` passes offline, using a fake runner that returns canned `claude -p` JSON.
- [ ] With `ANTHROPIC_API_KEY=x` exported, the fake runner receives an env without that key.

### Claude Code prompt - Phase 0

````text
Read CLAUDE.md. Implement ONLY Phase 0 (foundation) of CIEEA.

Create: pyproject.toml, config.example.yaml, .gitignore (config.yaml, .env, data/,
runs/, *.db, .venv), cieea/__init__.py, cieea/config.py, cieea/db.py, cieea/llm.py,
cieea/cli.py, tests/fakes.py, tests/test_phase0.py.

config.py: load config.yaml or config.example.yaml into a small dataclass/dict;
load .env if present (no python-dotenv; parse KEY=VALUE lines yourself).

db.py: sqlite3 with PRAGMA user_version migrations (list of SQL strings).
Migration 1 creates tables jobs, artifacts, llm_cache, usage exactly as below:
<paste the SQL block from the guide>
Helpers: connect, migrate, upsert_job, save_artifact (auto-increments version per
job+kind), latest_artifact(job_id, kind, schema) returning a pydantic model or None.

llm.py: class LLM(conn, cfg, runner=subprocess.run) with complete(task, prompt,
system) and structured(task, prompt, schema). Requirements:
- model per task from cfg llm.models; reject prompts > llm.max_prompt_chars
- cache key sha256(model|system|prompt) in llm_cache; log every call in usage
- run: claude -p --output-format json --model <m> --system-prompt <s> --tools ""
  --strict-mcp-config --no-session-persistence ; prompt via stdin; cwd = an empty
  dir under ~/.cache/cieea/claude-cwd; env without ANTHROPIC_API_KEY; timeout
- parse JSON stdout (result, is_error, usage.*); raise LLMError with stderr tail
- structured(): append schema + 'return only JSON', extract first JSON object
  (handle ``` fences), validate with pydantic, one retry with the error; cache
  only valid answers
- mode manual: write runs/_manual/prompt_NNN.md, wait for answer_NNN.md

cli.py (argparse): init-db, ask --task {extract,analyze,write} PROMPT, usage.

tests: FakeRunner returning canned claude JSON; test cache hit, usage logging,
API-key stripping, prompt-size guard, structured() retry on invalid JSON,
migrations idempotent. No network, no real claude.

Show me the plan first. Do not create files for later phases.
````

## Phase 1 - Inputs (job posting + master resume)

Phase 1 turns a pasted job posting into a structured `JobPosting` and your `.tex` resume into a reviewed `master_resume.yaml`: 1 Claude call per job, 1 call ever for the resume.

### Files

- `cieea/schemas.py`: `Requirement`, `JobPosting`, `Bullet`, `ResumeEntry`, `MasterResume`.
- `cieea/prompts.py`: `PARSE_JOB`, `IMPORT_RESUME`.
- `cieea/inputs.py`: loaders, cleaning, validation.
- CLI: `import-resume`, `validate-resume`, `add-job`, `show-job`.
- `tests/test_phase1.py`, `tests/fixtures/job_backend.txt`, `tests/fixtures/resume.tex`.

### master\_resume.yaml format

Ids are what make Phase 4's anti-fabrication check possible, so they must be stable: never renumber, only add.

```yaml
name: Jane Doe
email: jane@example.com
phone: "+1 555 0100"
location: Boston, MA
links: {GitHub: "https://github.com/janedoe", LinkedIn: "https://linkedin.com/in/janedoe"}
summary: Backend engineer focused on Python services and data pipelines.
skills:
  Languages: [Python, Go, SQL]
  Cloud & Infra: [AWS, Docker, Terraform]
experience:
  - id: exp1
    title: Software Engineer
    org: Acme Corp
    location: Remote
    start: 2022-06
    end: present
    bullets:
      - id: exp1.b1
        text: Built a FastAPI service handling 2M requests/day with p95 latency under 120 ms.
        skills: [Python, FastAPI, PostgreSQL, AWS]
projects: []
education: []
certifications: []
```

### Job posting flow (`cieea add-job data/jobs/acme-backend.txt --url <posting url>`)

1. Read the text file. You paste the posting from LinkedIn/Indeed/company site, because LinkedIn and Indeed pages are not fetched.
2. Clean deterministically to save tokens: normalise whitespace, drop duplicate lines, cap at 15,000 characters.
3. One `structured("extract", PARSE_JOB, JobPosting)` call.
4. Slug = `company-title` in kebab case; `upsert_job`, then `save_artifact(job_id, "job", posting)`.
5. `show-job <slug>` writes `runs/<slug>/job.md` for review.

`JobPosting` fields: `title, company, location, url, company_website, seniority, summary, responsibilities[], requirements[], tech_stack[]`. `Requirement` = `text, kind (skill|experience|education|certification|soft|other), must_have, keywords[]`.

### Resume import flow (`cieea import-resume my_resume.tex`)

1. Strip LaTeX comments (`%` not preceded by `\`) and the preamble before `\begin{document}`; this removes about a third of the tokens.
2. One `structured("extract", IMPORT_RESUME, MasterResume)` call, then write `data/master_resume.yaml`. Refuse to overwrite without `--force`.
3. `validate-resume` checks: ids unique, every bullet id starts with its entry id, no empty bullets, dates look like `YYYY-MM` or `present`. Print problems; exit code 1 if any.
4. **You review and edit the YAML by hand.** From now on it is the master copy; add new achievements there, not in `.tex`.

### Prompts to put in prompts.py

```text
PARSE_JOB = """Extract a structured job posting from the text below.
Split requirements into separate items. must_have=false for nice-to-have,
preferred or bonus items. Put concrete technologies (languages, frameworks,
clouds, databases, tools) in tech_stack and in each requirement's keywords,
using their common names (e.g. "PostgreSQL", not "Postgres DB").
Use null for anything not stated. Do not infer the company website.
JOB POSTING:
<<<
{text}
>>>"""

IMPORT_RESUME = """Convert this LaTeX resume body into structured data.
Copy wording verbatim after removing LaTeX markup. Add nothing.
Ids: exp1, exp2... for experience, proj1... for projects, edu1... for
education; bullet ids are <entry id>.b1, .b2 ... in order.
For each bullet list the skills/technologies it explicitly demonstrates.
RESUME:
<<<
{tex}
>>>"""
```

### Acceptance checks

- [ ] `cieea import-resume tests/fixtures/resume.tex` writes valid YAML; `validate-resume` passes.
- [ ] `cieea add-job tests/fixtures/job_backend.txt` creates one job and one `job` artifact; running it again hits the LLM cache (check `cieea usage`).
- [ ] Requirements marked "preferred" come back with `must_have: false`.
- [ ] `show-job` writes a readable `runs/<slug>/job.md`.
- [ ] `pytest -q` passes offline with FakeLLM returning canned JSON for both prompts.

### Claude Code prompt - Phase 1

```text
Read CLAUDE.md. Phase 0 is done (see cieea/db.py, cieea/llm.py). Implement ONLY
Phase 1: inputs.

1. cieea/schemas.py: pydantic v2 models Requirement, JobPosting, Bullet,
   ResumeEntry, MasterResume (fields as in the guide). MasterResume gets methods
   all_bullets() -> dict[id, Bullet] and all_skills() -> set[str] (lowercased).
2. cieea/prompts.py: PARSE_JOB and IMPORT_RESUME (text below).
3. cieea/inputs.py:
   - clean_job_text(text) -> str: normalise whitespace, drop duplicate lines,
     cap 15000 chars
   - add_job(conn, llm, path, url=None) -> slug: one llm.structured('extract',
     ...) call, upsert_job, save_artifact(job_id, 'job', posting)
   - strip_tex(tex) -> str: remove comments (unescaped %) and preamble
   - import_resume(llm, tex_path, out_path, force=False)
   - load_master(path) -> MasterResume; validate_master(m) -> list[str] problems
   - render_job_md(posting) -> str
4. cli.py: add import-resume, validate-resume, add-job, show-job.
5. tests/test_phase1.py + fixtures (a short fake job posting and a short .tex
   resume). Use FakeLLM; cover cleaning, must_have parsing, id validation,
   overwrite protection, cache reuse.

Prompts:
<paste PARSE_JOB and IMPORT_RESUME from the guide>

Do not implement URL fetching, research, gaps or documents yet. Plan first.
```

## Phase 2 - Company research and GitHub evidence

Phase 2 collects company facts and repo evidence with zero LLM tokens, then spends 2 Claude calls to turn them into a profile, job alignment and contribution ideas. It is the largest phase, so it is split into three prompts (2a, 2b, 2c); run each in a fresh conversation.

### Migration 2

```sql
CREATE TABLE http_cache (
  url TEXT PRIMARY KEY, status INTEGER, etag TEXT, last_modified TEXT,
  headers TEXT, body TEXT, fetched_at TEXT);
CREATE TABLE companies (
  id INTEGER PRIMARY KEY, name TEXT UNIQUE, website TEXT,
  github_orgs TEXT, profile TEXT, updated_at TEXT);
CREATE TABLE repos (
  full_name TEXT PRIMARY KEY, company_id INTEGER REFERENCES companies(id),
  evidence TEXT, scanned_at TEXT);
```

### 2a - Fetcher, tech taxonomy, website, pasted social text

**`research/http.py` - `Fetcher`**

- One `requests.Session` with the configured User-Agent. Per-host delay (`web.delay_s`).
- `robots.txt` check through `urllib.robotparser`, cached per host. Disallowed means skip and log, never bypass.
- Policy blocklist: `linkedin.com`, `facebook.com`, `indeed.com`, `glassdoor.com`, `instagram.com` raise `PolicyError` with a message telling you to paste text instead.
- SQLite cache: send `If-None-Match` / `If-Modified-Since`; on 304 reuse the body. TTL 7 days for web, 1 day for GitHub. `get_json()` and `get_text()`.
- GitHub: add `Authorization: Bearer $GITHUB_TOKEN` and `X-GitHub-Api-Version` headers. Read `X-RateLimit-Remaining`; when below 50, log a warning and stop deep scans.

**`research/techdetect.py`**

- `TAXONOMY: dict[str, list[str]]`: canonical name to aliases, about 150 entries (languages, frameworks, databases, clouds, infra, testing, data/ML). Examples: `"PostgreSQL": ["postgres", "postgresql", "psql"]`, `"Kubernetes": ["kubernetes", "k8s"]`, `"Next.js": ["next.js", "nextjs"]`.
- `PACKAGE_MAP`: package name to tech, e.g. `react` to React, `django` to Django, `boto3` to AWS, `pytest` to pytest, `jest` to Jest.
- `detect(text) -> set[str]` with word-boundary regex; `from_packages(names) -> set[str]`; `normalize(term) -> str`. Phase 3 reuses all three.

**`research/web.py`**

- Crawl from the company website, same domain only, at most 12 pages, prioritising paths containing about, product, platform, solutions, customers, careers, jobs, engineering, blog, tech, developers, docs, open-source, security.
- Extract main text with BeautifulSoup (drop `script`, `style`, `nav`, `footer`, `header`), cap 3,000 characters per page.
- Collect every `github.com/<org>` link and run `techdetect.detect` per page; keep `(tech, url)` pairs as evidence.

**`research/social.py`**

- Read `data/companies/<company-slug>/{linkedin,facebook,notes}.txt` if present: the About text, recent posts or job-related posts you copy by hand. Clean and cap at 8,000 characters total.

### 2b - GitHub evidence scanner (`research/github.py`)

1. **Find orgs.** Use the website's `github.com` links, plus `GET /search/users?q=<company>+type:org` (top 5). Print candidates with description and repo count; you confirm with `--org` (stored in `companies.github_orgs`). Never guess silently.
2. **List repos.** `GET /orgs/{org}/repos?type=public&sort=pushed&per_page=100`. Drop forks; flag archived; drop repos not pushed in 2 years.
3. **Pre-rank, 0 tokens.** `score = 3*job_term_overlap(name, description, topics, language) + recency_bonus + log10(stars+1)`. Deep-scan the top 15.
4. **Deep scan each repo** (about 8 to 10 API calls, all cached):

| Evidence | API call | How it is detected |
| --- | --- | --- |
| Languages | `GET /repos/{r}/languages` | bytes per language |
| File tree | `GET /repos/{r}/git/trees/{default_branch}?recursive=1` | one call gives every path |
| Tests | from tree | `tests/`, `test/`, `__tests__/`, `test_*.py`, `*_test.go`, `*.spec.ts`, `*.test.js`, `src/test/java/` |
| Test frameworks | dependency names | pytest, unittest, Jest, Vitest, Mocha, JUnit, RSpec, Cypress, Playwright |
| CI | from tree | `.github/workflows/*.yml`, `.gitlab-ci.yml`, `.circleci/config.yml`, `Jenkinsfile`, `azure-pipelines.yml` |
| Deployment | from tree, plus `GET /repos/{r}/deployments?per_page=10`, `GET /repos/{r}/releases?per_page=10` | `Dockerfile`, `docker-compose*.yml`, `helm/`, `Chart.yaml`, `k8s/`, `*.tf`, `serverless.yml`, `fly.toml`, `vercel.json`, `netlify.toml`, `Procfile`, `app.yaml`, `cdk.json` |
| Dependencies | `GET /repos/{r}/contents/{path}` with `Accept: application/vnd.github.raw` | parse `package.json`, `requirements*.txt`, `pyproject.toml` (tomllib), `go.mod`, `pom.xml` (xml.etree), `build.gradle*` (regex), `Cargo.toml`, `Gemfile`, `composer.json`; at most 3 manifests per repo |
| Commit activity | `GET /repos/{r}/commits?per_page=30` and `?since=<90 days ago>&per_page=100` | sha, date, author, first message line; count in last 90 days |
| Maintainers | `GET /repos/{r}/contributors?per_page=10` | login, contributions, profile URL (reused in Phase 6) |
| Newcomer issues | `GET /repos/{r}/issues?state=open&labels=good first issue` and `help wanted` | title, URL, labels; skip pull requests |
| Contribution rules | from tree | `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, CLA mention |

5. **Relevance.** `matched_job_terms` = job tech/keywords that appear in dependencies, languages, topics or the first 2,000 characters of the README. Store `relevance_score` and evidence file URLs (`https://github.com/{r}/blob/{branch}/{path}`) so every claim links to real code.

### 2c - Synthesis (2 Claude calls) and CLI

1. `structured("extract", COMPANY_PROFILE, CompanyProfile)` on condensed website plus social text (cap 25,000 characters).
2. `structured("analyze", ALIGN, AlignmentResult)` with the job, the profile and the top 8 repos condensed to `full_name, description, languages (top 3), matched_job_terms, test_frameworks, ci_files, deploy_files (first 5), commits_last_90d, newcomer issues (top 3)`.
3. Save a `ResearchReport` artifact and write `runs/<slug>/research.md`: company summary, a stack table with sources, a repo evidence table with links, alignment, contribution ideas.
4. CLI: `cieea find-orgs <slug> --site <url>`, `cieea research <slug> --site <url> --org <org> [--org <org2>] [--no-llm]`. `--no-llm` writes the deterministic report only.

Schemas: `CompanyProfile(name, website, about, products[], business_flows[], tech_stack[], engineering_signals[], github_orgs[], sources[])`, `RepoEvidence` (fields from the table above plus `matched_job_terms`, `relevance_score`), `AlignmentResult(job_alignment[{job_item, company_evidence, repo, evidence_url}], contribution_ideas[{repo, idea, why_relevant, effort, url}])`, `ResearchReport(company, repos, alignment)`.

### Prompts to put in prompts.py

```text
COMPANY_PROFILE = """Build a company profile for {company} using ONLY the material
below (website pages, careers/engineering pages, and text the user pasted from
LinkedIn/Facebook). business_flows: core user journeys and how the company makes
money, one line each. tech_stack: only technologies explicitly evidenced.
engineering_signals: concrete claims (scale, architecture, practices) each
ending with its source URL in brackets. sources: URLs used.
MATERIAL:
<<<
{material}
>>>"""

ALIGN = """JOB: {job}
COMPANY PROFILE: {company}
GITHUB EVIDENCE (condensed): {repos}
1. job_alignment: for each important responsibility/requirement, cite matching
   company evidence and, if any, the repo + evidence_url where it is visible in
   code, tests, CI or deployment files. Say "no public evidence" when none.
2. contribution_ideas: up to 6 small, genuinely useful contributions that
   exercise skills this job asks for. Prefer listed newcomer issues, missing
   tests, CI or docs gaps visible in the evidence. Give url, effort S/M/L, and
   why it is relevant. No trivial or spammy PRs."""
```

### Acceptance checks

- [ ] Fetching any linkedin.com URL raises `PolicyError`; a robots-disallowed path is skipped.
- [ ] Second `research` run makes no new network calls for cached URLs and no new Claude calls.
- [ ] `--no-llm` produces `research.md` with repo table, test/CI/deploy findings and evidence links.
- [ ] For a real org you know (try your own GitHub account), detected tests, CI and Dockerfiles match what you see on GitHub.
- [ ] Tests use recorded JSON fixtures for GitHub responses and a saved HTML page; no network.

### Claude Code prompt - Phase 2a

```text
Read CLAUDE.md. Phases 0-1 are done. Implement ONLY Phase 2a.
- db.py: add migration 2 (http_cache, companies, repos) as in the guide.
- cieea/research/__init__.py, http.py (Fetcher: session, User-Agent, per-host
  delay, robots.txt via urllib.robotparser, policy blocklist raising PolicyError
  for linkedin/facebook/indeed/glassdoor/instagram, SQLite cache with ETag /
  Last-Modified and TTL 7d web / 1d GitHub, get_text/get_json, GitHub auth
  headers + rate-limit tracking).
- techdetect.py: TAXONOMY (~150 canonical techs with aliases), PACKAGE_MAP,
  detect(text), from_packages(names), normalize(term).
- web.py: crawl_company(fetcher, site, max_pages=12) -> list[Page(url, title,
  text, techs, github_links)] with path prioritisation and bs4 cleaning.
- social.py: load_pasted(company_slug) reading data/companies/<slug>/*.txt.
- tests/test_phase2a.py using a fake session and saved HTML fixtures.
No GitHub scanning and no LLM calls yet. Plan first.
```

### Claude Code prompt - Phase 2b

```text
Read CLAUDE.md. Phase 2a is done (research/http.py, techdetect.py). Implement
ONLY Phase 2b: cieea/research/github.py plus RepoEvidence in schemas.py.
- find_orgs(fetcher, company, website_links) -> candidates (no auto-pick)
- list_repos(org): drop forks, flag archived, drop >2y inactive
- prerank(repos, job_terms) deterministic score as in the guide; top N
- scan_repo(full_name, job_terms) -> RepoEvidence using ONE recursive tree
  call plus languages, <=3 manifest contents (raw), commits (recent + 90d
  count), contributors, newcomer issues (good first issue, help wanted; skip
  PRs), releases, deployments. Detect tests/CI/deploy files with the path
  patterns in the guide; parse dependencies per ecosystem (json, tomllib,
  xml.etree, regex); infer test frameworks via techdetect.PACKAGE_MAP.
- evidence URLs: https://github.com/{repo}/blob/{branch}/{path}
- save each RepoEvidence to the repos table.
- tests/test_phase2b.py with recorded JSON fixtures (one Python repo, one
  Node repo). No network.
No LLM calls. Plan first.
```

### Claude Code prompt - Phase 2c

```text
Read CLAUDE.md. Phases 2a and 2b are done. Implement ONLY Phase 2c.
- schemas.py: CompanyProfile, AlignmentResult, ResearchReport (guide fields).
- prompts.py: COMPANY_PROFILE and ALIGN (text below).
- cieea/research/pipeline.py: run_research(conn, llm, fetcher, slug, site,
  orgs, use_llm=True): crawl + pasted text -> condense (cap 25000 chars) ->
  extract call; scan repos -> condense top 8 (fields in guide) -> analyze call;
  save_artifact(job_id, 'research', report); write runs/<slug>/research.md
  with tables and evidence links. use_llm=False skips both calls.
- cli.py: find-orgs, research (--site, --org repeatable, --no-llm).
- tests/test_phase2c.py with FakeLLM; assert prompt sizes stay under caps.
Prompts:
<paste COMPANY_PROFILE and ALIGN from the guide>
Plan first.
```

## Phase 3 - Gap analysis

Phase 3 scores your resume against the job in Python, then spends 1 Claude call to judge each requirement and pick an action; the final verdict is computed by rules, not by the model, so it stays consistent across jobs.

### Files

- `cieea/analysis.py`: coverage scoring, pre-classification, verdict rules, report rendering.
- `cieea/data/certs.yaml`: curated certification list (the model may only pick from it or from certs the posting names).
- `schemas.py`: `GapItem`, `GapReport`. `prompts.py`: `GAPS`. CLI: `cieea gaps <slug>`.

### Step 1 - deterministic coverage (0 tokens)

1. Job terms = `normalize()` of `tech_stack` plus every requirement's `keywords`. Weight 2 for must-have, 1 for nice-to-have.
2. Resume terms = `MasterResume.all_skills()` plus `techdetect.detect()` over every bullet's text.
3. `match_score = 100 * matched_weight / total_weight`, rounded to an integer.
4. Pre-status per requirement:
   - **strong**: a keyword appears in a bullet's text (demonstrated); record those bullet ids.
   - **partial**: the keyword is only in the skills list, or only a related term matches.
   - **missing**: no match.
5. Bonus terms = technologies seen in 3+ of the company's scanned repos (dependencies, CI, deployment) that the job did not list but you do have. These are worth surfacing too.

### Step 2 - one Claude call (`analyze`)

Send only: requirements with pre-status and bullet ids, the text of those bullets, missing terms, the 5 strongest repo alignments, and the allowed certification list. The model returns `GapItem`s: `requirement, status, resume_evidence[bullet ids], action, detail, priority`, plus `suggested_certifications` and `keywords_to_surface`.

Actions:

| Action | When | What you do next |
| --- | --- | --- |
| `reword` | you have it, the resume under-sells it or uses other words | Phase 4 handles it automatically |
| `add_project` | no hands-on evidence; a small project would prove it | build it, add bullets to master YAML |
| `contribute_oss` | best proven in one of the company's public repos | pick a Phase 2 contribution idea |
| `certification` | posting requires a cert, or cloud/security/compliance area where certs screen candidates | from `certs.yaml` only |
| `learn` | foundational gap; claiming it now would be dishonest | study first, do not add to resume |

### Step 3 - verdict by rules

- `certify_or_upskill_first`: a required certification is missing, or 3+ must-haves are `missing`.
- `rewrite_plus_evidence`: 1 or 2 must-haves are `missing`, or any must-have needs `add_project` / `contribute_oss`.
- `rewrite_only`: every must-have is `strong` or `partial`.

Python also validates the reply: every bullet id cited must exist in the master resume, and every suggested certification must be in `certs.yaml` or named in the posting. Invalid items are dropped with a warning.

### certs.yaml starter (verify names and links before use; exams change)

```yaml
AWS: ["AWS Certified Developer - Associate", "AWS Certified Solutions Architect - Associate"]
Azure: ["Microsoft Azure Developer Associate (AZ-204)", "Microsoft Azure Administrator (AZ-104)"]
Google Cloud: ["Google Cloud Associate Cloud Engineer"]
Kubernetes: ["Certified Kubernetes Application Developer (CKAD)", "Certified Kubernetes Administrator (CKA)"]
Terraform: ["HashiCorp Certified: Terraform Associate"]
Security: ["CompTIA Security+"]
```

### Prompt to put in prompts.py

```text
GAPS = """Judge how well the candidate meets each job requirement.
REQUIREMENTS with pre-status from keyword matching: {requirements}
SUPPORTING BULLETS (id: text): {bullets}
TERMS NOT FOUND IN RESUME: {missing}
COMPANY / REPO SIGNALS: {signals}
ALLOWED CERTIFICATIONS: {certs}
For each requirement return a GapItem. You may upgrade or downgrade the
pre-status only with a reason in detail. resume_evidence must use only the
bullet ids given. Choose action per these rules: {action_rules}.
suggested_certifications only from ALLOWED CERTIFICATIONS, each with why.
keywords_to_surface: job terms the candidate truly has, to appear verbatim."""
```

### Acceptance checks

- [ ] `match_score` is the same on every run for the same inputs, with or without the LLM.
- [ ] A requirement found only in the skills list is `partial`, not `strong`.
- [ ] A fake LLM reply citing an unknown bullet id or a cert outside the list is filtered out.
- [ ] Verdict rules are unit-tested for all three outcomes.
- [ ] `runs/<slug>/gaps.md` shows score, a requirement table, and actions sorted by priority.

### Claude Code prompt - Phase 3

```text
Read CLAUDE.md. Phases 0-2 are done. Implement ONLY Phase 3: gap analysis.
- schemas.py: GapItem, GapReport (match_score, items, verdict, verdict_reason,
  suggested_certifications[{name, why}], keywords_to_surface, bonus_terms).
- cieea/data/certs.yaml (starter list from the guide) packaged as data.
- analysis.py:
  coverage(job, master) -> (score, per-requirement pre-status + bullet ids,
    missing terms) using techdetect.normalize/detect; weights 2/1
  bonus_terms(research, master) -> techs in >=3 repos the job omitted but the
    candidate has
  judge(llm, ...) -> one llm.structured('analyze', GAPS, ...) call with a
    condensed payload (only the fields in the guide)
  validate_items(items, master, certs, job) -> drop unknown bullet ids and
    disallowed certs, with warnings
  decide_verdict(items, job) -> rules from the guide (pure function)
  render_gaps_md(report) -> markdown
- cli.py: gaps <slug> [--no-llm] (no-llm: deterministic statuses, actions
  'reword' for partial and 'add_project' for missing).
- tests/test_phase3.py: scoring determinism, partial vs strong, filtering,
  all verdict branches. FakeLLM only.
Prompt:
<paste GAPS from the guide>
Plan first.
```

## Phase 4 - LaTeX resume and cover letter

Phase 4 spends 2 Claude calls (plus at most 1 repair each) to tailor the resume and write the cover letter, then Python validates every line against your master resume before Jinja2 renders `.tex` files for Overleaf.

### Files

- `cieea/documents.py`: tailoring, validation, rendering, optional compile, Overleaf zip.
- `cieea/templates/resume.tex.j2`, `cieea/templates/cover_letter.tex.j2`.
- `schemas.py`: `TailoredBullet`, `TailoredEntry`, `TailoredResume`, `CoverLetter`. `prompts.py`: `TAILOR`, `COVER`.
- CLI: `cieea docs <slug> [--compile] [--zip]`.

### Jinja2 set-up for LaTeX

LaTeX uses `{`, `}` and `%` heavily, so change Jinja's delimiters and escape every value:

```python
env = jinja2.Environment(
    loader=jinja2.PackageLoader("cieea", "templates"),
    block_start_string="((*", block_end_string="*))",
    variable_start_string="(((", variable_end_string=")))",
    comment_start_string="((=", comment_end_string="=))",
    trim_blocks=True, lstrip_blocks=True, autoescape=False,
    finalize=tex_escape)          # escapes & % $ # _ { } ~ ^ \ in every value
```

In the template, a loop looks like `((* for b in entry.bullets *)) \item ((( b.text ))) ((* endfor *))`. Mark the few values that are already LaTeX (URLs inside `\href`) with a `|safe_url` filter that only escapes `%` and `#`.

**Keep your Overleaf look:** copy your current resume's preamble and macros into `resume.tex.j2` unchanged, and replace only the content with loops. Prefer a single column without tables or icons, because some applicant tracking systems parse those badly.

### Tailoring flow

1. Send the condensed job, `keywords_to_surface`, the gap items marked `reword`, and every master bullet as `id: text [skills]`.
2. Receive `TailoredResume(summary, skills{group: [..]}, experience[{source_id, bullets[{source_id, text}]}], projects[...], include_education_ids[])`.
3. **Validate in Python (the anti-fabrication gate):**

| Check | Rule |
| --- | --- |
| Source exists | every entry and bullet `source_id` exists in `master_resume.yaml` |
| No new numbers | numbers in a tailored bullet (`\d+(\.\d+)?[%kKmM+]?`) are a subset of the source bullet's numbers |
| No new technology | `techdetect.detect(tailored)` is a subset of the techs in the source bullet's text and skills |
| Skills section | every listed skill is in `MasterResume.all_skills()` |
| Fit | each bullet 220 characters or fewer; at most 5 bullets per role and 16 overall |
| Facts in summary | numbers and techs in the summary must appear somewhere in the master resume |

4. If anything fails, make one repair call listing the violations. Any bullet still failing falls back to its original master text, with a warning.
5. Write `runs/<slug>/changes.md`: each bullet's master text beside the tailored text, so you can review every change in a minute.

### Cover letter flow

- One `write` call returns `CoverLetter(recipient, opening, body[], closing, facts_used[{claim, source_url}])`.
- Validate: 250 to 380 words; every `source_url` in `facts_used` is in the research report's sources or repo URLs; numbers appear in the tailored resume. A contribution is mentioned only if you list a real PR URL with `--contribution <url>`.

### Render, compile, upload

- Write `runs/<slug>/resume.tex` and `cover_letter.tex`.
- `--compile`: if `latexmk` is on PATH, run `latexmk -pdf -interaction=nonstopmode -halt-on-error` in that folder; parse the log for `Output written on resume.pdf (N page` and warn when N is more than 1.
- `--zip`: create `runs/<slug>/overleaf.zip`; in Overleaf choose New Project, then Upload Project.

### Prompts to put in prompts.py

```text
TAILOR = """Tailor this resume for {title} at {company} WITHOUT fabrication.
Rules:
- Only select, reorder, shorten and reword existing bullets. Every output
  bullet carries the source_id of the master bullet it comes from and claims
  nothing that bullet does not support: no new numbers, tools, scope or titles.
- Use these job terms verbatim where the source bullet truly supports them:
  {keywords}
- Start with a strong verb; outcome + technology; max 220 characters.
- 3-5 bullets for recent roles, fewer for older ones; drop irrelevant ones.
- skills: only skills from the master resume, grouped, most relevant first.
- summary: 2 sentences specific to this role, using only true facts.
GAPS TO ADDRESS BY REWORDING: {reword_items}
JOB (condensed): {job}
MASTER BULLETS (id: text [skills]): {bullets}"""

COVER = """Write a cover letter for {title} at {company}.
250-350 words, 3-4 body paragraphs, plain and confident, no cliches.
Paragraph 1: why this company, citing 1-2 concrete facts from RESEARCH; put
each in facts_used with its source_url. Middle: map 2-3 real achievements from
the RESUME to the top requirements. Mention a contribution only if one is
listed here: {contribution}. Use only facts from RESUME and RESEARCH.
JOB: {job}
RESEARCH (facts with URLs): {research}
RESUME: {resume}"""
```

### Acceptance checks

- [ ] A fake reply containing a new metric ("cut cost 40%" when the source has no 40) is caught and the bullet falls back to master text.
- [ ] A fake reply adding "Kubernetes" to a bullet whose source never mentions it is caught.
- [ ] Text containing `& % $ # _` compiles without LaTeX errors.
- [ ] `cieea docs <slug> --compile` gives a one-page `resume.pdf` for the fixture resume (if TeX is installed).
- [ ] The zip uploads to Overleaf and compiles there with pdfLaTeX.

### Claude Code prompt - Phase 4

```text
Read CLAUDE.md. Phases 0-3 are done. Implement ONLY Phase 4: documents.
- schemas.py: TailoredBullet, TailoredEntry, TailoredResume, CoverLetter
  (with facts_used[{claim, source_url}]).
- prompts.py: TAILOR and COVER (text below).
- documents.py:
  tex_escape(value); make_env() with ((* *)) / ((( ))) / ((= =)) delimiters,
    finalize=tex_escape, safe_url filter
  tailor(llm, job, gaps, master) -> TailoredResume (one 'write' call)
  validate_tailored(t, master) -> list[violation] implementing the table in the
    guide (source ids, numbers subset, techdetect subset, skills subset, length)
  repair once, then fall back per bullet to master text
  cover_letter(llm, job, research, tailored, contribution=None) + validation
  render(slug, ...) -> resume.tex, cover_letter.tex, changes.md
  compile_pdf(dir) via latexmk if present; page-count warning from the log
  make_overleaf_zip(dir)
- templates/resume.tex.j2: clean one-column pdflatex template (article,
  geometry, enumitem, titlesec, hyperref); sections Summary, Skills,
  Experience, Projects, Education, Certifications.
- templates/cover_letter.tex.j2: simple letter layout.
- cli.py: docs <slug> [--compile] [--zip] [--contribution URL].
- tests/test_phase4.py: escaping, every validation rule, fallback, rendering;
  compile test skipped if latexmk is missing. FakeLLM only.
Prompts:
<paste TAILOR and COVER from the guide>
Plan first.
```

## Phase 5 - Application packet and tracker

Phase 5 prepares everything you need to apply in about five minutes and tracks the application in SQLite; you submit by hand, because LinkedIn and Indeed prohibit automated applying. It costs 0 Claude calls, or 1 if you ask for screening-question answers.

### Files

- `cieea/apply.py`, `data/profile.yaml` (your standard answers), migration 3.
- CLI: `packet`, `open`, `applied`, `tracker`, `followups`.

### Migration 3

```sql
CREATE TABLE applications (
  id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id),
  channel TEXT CHECK (channel IN ('company_site','linkedin','indeed','referral','other')),
  applied_on TEXT, status TEXT DEFAULT 'applied',  -- applied|screen|interview|offer|rejected|withdrawn
  follow_up_on TEXT, resume_version INTEGER, notes TEXT);
```

### data/profile.yaml (you fill it; the tool never invents these)

```yaml
work_authorization: "Authorized to work in the US"
needs_sponsorship: false
earliest_start: "2 weeks notice"
relocation: "Open to Boston or remote"
salary_expectation: null      # leave null to answer case by case
links: {GitHub: "...", LinkedIn: "...", Portfolio: "..."}
```

### `cieea packet <slug>` writes runs/\<slug>/packet.md

1. **Recommended channel.** Detect the applicant tracking system from the posting URL (`boards.greenhouse.io` / `job-boards.greenhouse.io`, `jobs.lever.co`, `myworkdayjobs.com`, `jobs.ashbyhq.com`, `smartrecruiters.com`). Prefer the company's own system, then LinkedIn, then Indeed, and say why. If Phase 6 finds a referral path, recommend getting the referral before applying.
2. **Files.** Resume PDF and cover letter renamed to `First_Last_Resume_Company.pdf`, with paths and a reminder to export from Overleaf if you did not compile locally.
3. **Keyword check.** Strip LaTeX from the rendered resume and report which `keywords_to_surface` appear verbatim (for example 11/13), listing the missing ones.
4. **Ready-to-paste fields.** Profile answers, a 2-3 sentence "Why this company" taken from the cover letter's first paragraph, and links.
5. **Optional screening answers.** `--questions q.txt` makes one `write` call that answers from the resume and profile only, 120 words maximum each. Sensitive fields such as salary, sponsorship and demographics are taken from `profile.yaml` or left for you.
6. **Checklist** as tick boxes: PDF opens, one page, filename, cover letter uploaded, answers reviewed, submitted, confirmation email saved.

### Tracking

- `cieea open <slug>` opens the posting URL in your browser (`webbrowser` module).
- `cieea applied <slug> --channel company_site [--date 2026-12-01]` records the application; `follow_up_on` defaults to applied date + 7 days; `resume_version` = the latest resume artifact version.
- `cieea tracker [--status interview]` prints a table; `--csv` exports it.
- `cieea followups` lists applications whose follow-up date has passed and that are still `applied`.

### Acceptance checks

- [ ] A Greenhouse URL is detected and the company site is recommended.
- [ ] Keyword coverage matches a hand count on the fixture resume.
- [ ] With `salary_expectation: null`, the packet leaves the salary field for you.
- [ ] `followups` shows an application dated 8 days ago and hides one dated 3 days ago.
- [ ] No code path submits a form or contacts any site other than opening a browser tab.

### Claude Code prompt - Phase 5

```text
Read CLAUDE.md. Phases 0-4 are done. Implement ONLY Phase 5: application packet
and tracker.
- db.py: migration 3 (applications table as in the guide).
- apply.py:
  detect_ats(url) for greenhouse, lever, workday, ashby, smartrecruiters
  recommend_channel(job, ats) with a one-line reason
  keyword_coverage(resume_tex, keywords) after stripping LaTeX commands
  load_profile('data/profile.yaml'); never invent missing values
  screening_answers(llm, questions, tailored, profile) -> one 'write' call,
    <=120 words each, sensitive fields only from profile
  build_packet(slug) -> runs/<slug>/packet.md (sections in the guide) and
    copies PDFs with First_Last_Resume_Company.pdf names if present
  record_application, list_applications, due_followups
- cli.py: packet <slug> [--questions FILE], open <slug>, applied <slug>
  --channel C [--date D], tracker [--status S] [--csv], followups.
- tests/test_phase5.py: ATS detection, coverage, profile null handling,
  follow-up dates (freeze 'today' via a parameter). No network.
No automated form filling or submission. Plan first.
```

## Phase 6 - Networking and referral contacts

Phase 6 builds a ranked list of people worth contacting, each with a ready search link and a draft connection note. It uses 1 Claude call for all notes and never scrapes LinkedIn: you click the links, pick real people, and send the notes yourself.

### Files

- `cieea/networking.py`, migration 4, `prompts.py`: `NOTES`.
- CLI: `contacts`, `contacted`, `outreach`.

### Migration 4

```sql
CREATE TABLE contacts (
  id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES jobs(id),
  category TEXT, who TEXT, why TEXT, find_url TEXT, note_draft TEXT,
  status TEXT DEFAULT 'to_contact',   -- to_contact|requested|connected|replied|referred
  next_action_on TEXT, notes TEXT);
```

### Contact categories, in priority order

| Priority | Category | How the target is built | Link generated |
| --- | --- | --- | --- |
| 1 | Repo maintainer | top contributors from Phase 2 whose public GitHub profile `company` field matches the company (`GET /users/{login}`, cached) | GitHub profile, plus a LinkedIn people search for name + company |
| 2 | Team engineer | job title + top 2 job technologies | LinkedIn people search |
| 3 | Hiring manager | "engineering manager" / "head of" + team words from the job title | LinkedIn people search |
| 4 | Alumni | company + your school from config | LinkedIn people search |
| 5 | Recruiter | "technical recruiter" / "talent acquisition" | LinkedIn people search |
| 6 | Engineering leader | "VP Engineering", "CTO", "Director of Engineering" | LinkedIn people search |

LinkedIn people search URL: `https://www.linkedin.com/search/results/people/?keywords=<url-encoded words>`. Add a web-search alternative for each one: `https://www.google.com/search?q=site:linkedin.com/in "<Company>" "<role words>"`. Store only public GitHub fields (login, name, company, profile URL); never collect emails.

### Notes and follow-up

- One `write` call drafts all notes, each at most 280 characters, because LinkedIn caps connection notes at 300. Each note names the role, one specific shared point (their repo, team or school) and a light ask: advice or a 15-minute chat, not a referral in the first message.
- `contacts.md` also holds two plain templates, no Claude call needed: a thank-you after connecting, and the referral ask after a conversation (includes job link, resume link, 2-line fit summary).
- Free LinkedIn accounts limit personalised invitations, so the list is ranked: send the top 5 to 10 first.
- `cieea contacted <id> --status requested` sets `next_action_on` to +5 days; `cieea outreach` lists what is due.

### Prompt to put in prompts.py

```text
NOTES = """Write LinkedIn connection notes for a candidate applying to {title}
at {company}. One note per target, same order, each <= 280 characters, no
emojis, no flattery, no "hope this finds you well". Mention the role, one
specific shared point from the target's line, and a light ask (advice or a
short chat). Do not ask for a referral. Do not invent facts about the target.
CANDIDATE HIGHLIGHTS (true facts): {highlights}
TARGETS (category | who | why): {targets}
Return JSON {{"notes": ["..."]}}"""
```

### Acceptance checks

- [ ] Search URLs are correctly URL-encoded and open the right LinkedIn search.
- [ ] Every note is 280 characters or fewer; longer ones are trimmed at a sentence boundary or sent back for one repair.
- [ ] A maintainer whose GitHub `company` does not match is listed as "community maintainer", not as an employee.
- [ ] No code fetches any linkedin.com page (the Fetcher's `PolicyError` test covers this).
- [ ] `outreach` shows only contacts whose next action is due.

### Claude Code prompt - Phase 6

```text
Read CLAUDE.md. Phases 0-5 are done. Implement ONLY Phase 6: networking.
- db.py: migration 4 (contacts table as in the guide).
- networking.py:
  linkedin_people_url(words), xray_url(company, words)
  maintainer_targets(fetcher, repos, company): GET /users/{login} via the
    Fetcher cache; match profile company field (normalise '@', case, Inc/LLC)
  build_targets(job, research, config) -> list[ContactTarget] in the priority
    order of the guide
  draft_notes(llm, job, tailored, targets) -> one 'write' call; enforce
    <=280 chars
  render_contacts_md(...) incl. thank-you and referral-ask templates
  save/update contacts; due_outreach(today)
- schemas.py: ContactTarget(category, who, why, find_url, note_draft).
- prompts.py: NOTES (text below).
- cli.py: contacts <slug> [--no-llm], contacted <id> --status S, outreach.
- tests/test_phase6.py: URL encoding, company matching, note length, due
  dates. FakeLLM and fixtures only.
Never fetch linkedin.com. Plan first.
Prompt:
<paste NOTES from the guide>
```

## Token budget, troubleshooting and guardrails

A full run for one job costs about 6 Claude calls (8 with repairs and screening answers); every re-run of an unchanged step costs 0 because of the SQLite cache.

### Run-time Claude calls per job

| Step | Calls | Task / model | Input cap |
| --- | --- | --- | --- |
| Parse job (Phase 1) | 1 | extract / haiku | 15,000 chars |
| Company profile (Phase 2) | 1 | extract / haiku | 25,000 chars |
| Alignment + contribution ideas (Phase 2) | 1 | analyze / sonnet | top 8 repos, condensed |
| Gap judgment (Phase 3) | 1 | analyze / sonnet | requirements + cited bullets only |
| Tailor resume (Phase 4) | 1 (+1 repair) | write / sonnet | master bullets |
| Cover letter (Phase 4) | 1 (+1 repair) | write / sonnet | tailored resume + research facts |
| Screening answers (Phase 5, optional) | 0-1 | write / sonnet | your questions |
| Connection notes (Phase 6) | 1 | write / sonnet | target list |
| Resume import | 1 ever | extract / haiku | your .tex body |

Build-time tips: one fresh conversation per phase prompt, Plan mode first, and paste only the prompt; CLAUDE.md carries the rest. Check `cieea usage` weekly to see which step spends most.

### Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `claude -p` says not logged in | Claude Code never signed in on this machine | run `claude` once interactively and log in with your Pro account |
| Charges appear on an API account | `ANTHROPIC_API_KEY` set somewhere | unset it; `llm.py` strips it, but check your shell profile too |
| Usage limit reached | Pro limits are shared with chat and Claude Code | wait for the reset, or set `llm.mode: manual` and paste prompts into another chat app |
| `unknown option` from claude | flag renamed in a newer Claude Code | `claude --help`, update the command in `llm.py` |
| Invalid JSON twice | prompt too long or schema too complex | lower the input cap; split the schema; check the raw reply in the log |
| GitHub 403 / 429 | rate limit, often no token | set `GITHUB_TOKEN`; the cache prevents repeats |
| Website pages empty | JavaScript-rendered site or robots.txt disallow | paste key page text into `data/companies/<slug>/notes.txt` |
| LaTeX `Missing $ inserted` | unescaped `_` or `%` | make sure every value goes through `tex_escape` |
| Overleaf compile fails, local works | package or compiler mismatch | set Overleaf compiler to pdfLaTeX; remove packages Overleaf lacks |

### Guardrails

- **Honesty.** The tailored resume can only re-express what `master_resume.yaml` already says. To close a real gap, do the work first (project, contribution, certification), then add it to the master file.
- **Platform rules.** LinkedIn, Facebook and Indeed pages are never fetched, and nothing is submitted or sent automatically. You paste text in, and you click submit and send.
- **Open-source etiquette.** Read `CONTRIBUTING.md`, comment on an issue before starting, keep PRs small, and follow the CLA if one is required. A single useful merged PR impresses more than several trivial ones.
- **Privacy.** Store only public GitHub profile fields; keep `cieea.db`, `data/` and `.env` out of Git.