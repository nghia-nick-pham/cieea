# CIEEA User Guide

CIEEA (Career Intelligence & Engineering Evidence Agent) helps you apply for one job at a
time. It runs on your machine:

1. Parses a job posting you paste.
2. Researches the company, including its public GitHub code.
3. Scores your resume against the job and tells you what to do about the gaps.
4. Writes a tailored LaTeX resume and cover letter, using only facts from your master resume.
5. Prepares an application packet and tracks your applications.
6. Builds a ranked list of people to contact, with draft connection notes.

**What CIEEA never does:** it never submits an application, never sends a message and never
fetches LinkedIn, Facebook, Indeed, Glassdoor or Instagram pages. You paste text in, and you
click submit and send.

---

## 1. Install

You need Python 3.11+ and Git. A TeX distribution (TeX Live or MiKTeX) is optional; you can
use Overleaf instead.

```bat
git clone <your repo> cieea
cd cieea
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
cieea init-db
```

`cieea init-db` creates `cieea.db`. Running it again is harmless; it only applies missing
migrations.

### Claude login

CIEEA calls Claude Code (`claude -p`) for the few steps that need judgment or writing.

1. Run `claude` once interactively and sign in with your Claude account.
2. Make sure `ANTHROPIC_API_KEY` is **not** set in your shell. Otherwise usage is billed to that
   API key instead of your plan. CIEEA strips it from its own calls, but check your profile too.
3. Test it: `cieea ask --task extract "Reply with the word OK"`.

### GitHub token (recommended)

Create a fine-grained personal access token with read-only access to public repositories. Put
it in `.env` in the project folder:

```text
GITHUB_TOKEN=github_pat_...
```

Without a token GitHub allows 60 requests per hour; with one, 5,000.

---

## 2. Configure

Copy `config.example.yaml` to `config.yaml` (it is git-ignored) and edit it:

```yaml
llm:
  mode: claude_code          # or "manual" (see section 7)
  timeout_s: 300
  max_prompt_chars: 60000    # refuses accidentally huge prompts
  models: {extract: haiku, analyze: sonnet, write: sonnet}
github:
  token_env: GITHUB_TOKEN
web:
  user_agent: "CIEEA/0.1 (personal job research; contact: you@example.com)"
  delay_s: 1.0
paths:
  db: cieea.db
  runs: runs
networking:
  school: "Boston University"   # for alumni searches; null to skip
```

Put a real contact address in `user_agent`; websites see it when CIEEA crawls them.

---

## 3. Your input files (`data/`, git-ignored)

| File | What it holds | Who writes it |
| --- | --- | --- |
| `data/master_resume.yaml` | Your master resume: every true fact CIEEA may use | Imported once, then **you** edit it |
| `data/profile.yaml` | Standard application answers | You |
| `data/jobs/<name>.txt` | A job posting you copied | You (paste) |
| `data/companies/<company-slug>/linkedin.txt`, `facebook.txt`, `notes.txt` | Company text you copied from social sites | You (paste, optional) |

### Master resume

Import your existing `.tex` resume once (1 Claude call):

```bat
cieea import-resume my_resume.tex
cieea validate-resume
```

Then **review and edit `data/master_resume.yaml` by hand**. From now on it is the master copy.

- Every entry and bullet has a stable id (`exp1`, `exp1.b1`, ...). Never renumber ids; only
  add new ones.
- Add new achievements here, not in a `.tex` file.
- The tailored resume can only re-express what this file says. To close a real gap, do the
  work first, then add it here.

`validate-resume` checks for unique ids, bullet ids that start with their entry id, no empty
bullets, and dates written as `YYYY-MM` or `present`.

### Profile

```yaml
work_authorization: "Authorized to work in the US"
needs_sponsorship: false
earliest_start: "2 weeks notice"
relocation: "Open to Boston or remote"
salary_expectation: null      # null = answer case by case
links: {GitHub: "https://github.com/you", LinkedIn: "https://linkedin.com/in/you",
        Resume: "https://..."}
```

CIEEA never invents these values. Anything left `null` shows up as "left for you".

---

## 4. The workflow for one job

Each step reads its inputs from the database, so you can re-run any step on its own after
editing its inputs. A re-run of an unchanged step is served from the cache and costs 0 tokens.

### Step 1: Add the job (1 call)

Copy the full posting text into a file, then:

```bat
cieea add-job data/jobs/acme-backend.txt --url https://jobs.lever.co/acme/123
cieea show-job acme-backend-engineer
```

`add-job` prints the job's **slug** (`company-title`, e.g. `acme-backend-engineer`). Every
later command takes that slug. `show-job` writes `runs/<slug>/job.md`; check that requirements
marked "preferred" came out as nice-to-have.

The URL is stored but never fetched.

### Step 2: Research the company (0-2 calls)

```bat
cieea find-orgs acme-backend-engineer --site https://acme.com
```

This lists possible GitHub organisations. CIEEA never picks one for you. Confirm the right
one(s):

```bat
cieea research acme-backend-engineer --site https://acme.com --org acme --org acme-labs
```

Research crawls up to 12 pages of the company site (respecting `robots.txt`), reads your
pasted text in `data/companies/<company-slug>/`, scans the top public repos (tests, CI,
deployment files, dependencies, maintainers, newcomer issues), and makes 2 Claude calls for a
company profile and job alignment.

- Output: `runs/<slug>/research.md` with a stack table, repo evidence linked to real files,
  alignment, and contribution ideas.
- `--no-llm` writes the deterministic report only (0 tokens).
- If the site renders with JavaScript or blocks crawling, paste key page text into
  `data/companies/<company-slug>/notes.txt`.

### Step 3: Gap analysis (0-1 call)

```bat
cieea gaps acme-backend-engineer
```

Output: `runs/<slug>/gaps.md`, with a match score, a requirement table and actions by
priority.

- **Match score** is computed in Python and is the same on every run.
- **Statuses:** `strong` means a bullet demonstrates it; `partial` means it appears only in your
  skills list, or only a related term matches; `missing` means it was not found.
- **Actions:**

| Action | What you do |
| --- | --- |
| `reword` | nothing; step 4 handles it |
| `add_project` | build a small project, then add bullets to the master YAML |
| `contribute_oss` | pick a contribution idea from `research.md` |
| `certification` | consider a certification from the curated list |
| `learn` | study first; do not claim it yet |

- **Verdict:** `rewrite_only`, `rewrite_plus_evidence` or `certify_or_upskill_first`. It is
  decided by fixed rules, not by the model.
- `--no-llm` gives deterministic statuses only.

### Step 4: Resume and cover letter (2 calls, up to 2 repairs)

```bat
cieea docs acme-backend-engineer --compile --zip
```

Outputs in `runs/<slug>/`:

- `resume.tex` and `cover_letter.tex`
- `changes.md`: each master bullet beside its tailored version. **Read it.** It takes a minute.
- with `--compile`, `resume.pdf` and `cover_letter.pdf` (needs `latexmk`), plus a warning if
  the resume is longer than one page
- with `--zip`, `overleaf.zip`. In Overleaf choose New Project, then Upload Project, and set the
  compiler to pdfLaTeX.

Every tailored bullet is checked against its master bullet: no new numbers, no new
technologies, skills only from your master resume, 220 characters at most. A bullet that still
fails after one repair falls back to your original text. The cover letter cites only
researched facts with their source URLs.

Mention an open-source contribution only if it is real:
`--contribution https://github.com/acme/fleet-api/pull/42`.

### Step 5: Packet and apply (0-1 call)

```bat
cieea packet acme-backend-engineer
cieea packet acme-backend-engineer --questions questions.txt
```

`runs/<slug>/packet.md` contains:

1. The recommended channel (the company's own applicant tracking system first) and why.
2. PDFs copied as `First_Last_Resume_Company.pdf` / `First_Last_CoverLetter_Company.pdf`.
   Without local PDFs, export them from Overleaf into `runs/<slug>/` and re-run.
3. A keyword check: which `keywords_to_surface` appear in the resume (for example 11/13).
4. Ready-to-paste fields from your profile, plus "Why this company".
5. Optional screening answers (`--questions`: one question per line, 1 call, 120 words max).
   Salary, sponsorship, authorization and demographic questions are answered only from your
   profile or left for you.
6. A checklist.

Then apply **yourself**:

```bat
cieea open acme-backend-engineer
cieea applied acme-backend-engineer --channel company_site
```

`--channel` is one of `company_site`, `linkedin`, `indeed`, `referral` or `other`. Add
`--date 2026-12-01` to backdate. The follow-up date is set to 7 days after applying.

### Step 6: Networking (0-1 call)

```bat
cieea contacts acme-backend-engineer
```

`runs/<slug>/contacts.md` lists, in priority order:

1. **Repo maintainers.** Top contributors whose public GitHub profile names the company.
   Contributors who don't are listed as *community maintainer*: they are not necessarily
   employees.
2. Team engineers (job title + top technologies)
3. The hiring manager
4. Alumni from `networking.school`
5. Recruiters
6. Engineering leaders

Each row has a LinkedIn people-search link, a Google search alternative, and a draft
connection note of 280 characters or fewer. The notes come from one Claude call and never ask
for a referral. The file also has a thank-you template and a referral-ask template.

How to use it:

1. Click a link and pick a **real person** yourself. A row describes a kind of person; it is
   not a specific contact.
2. Edit the note so it fits that person, then send it yourself. Free LinkedIn accounts limit
   personalised invitations, so send the top 5-10 first.
3. Record what you did, using the contact's id from the table:

```bat
cieea contacted 3 --status requested     # follow-up scheduled in 5 days
cieea contacted 3 --status connected
cieea contacted 3 --status replied
cieea contacted 3 --status referred      # clears the follow-up
cieea outreach                           # what is due today
```

`--no-llm` builds the list and links without notes. Re-running `contacts` refreshes untouched
rows and keeps the ones you have updated.

---

## 5. Tracking

```bat
cieea tracker                      # all applications
cieea tracker --status interview   # applied|screen|interview|offer|rejected|withdrawn
cieea tracker --csv > apps.csv
cieea followups                    # still 'applied' and due for a follow-up
cieea outreach                     # networking follow-ups due
```

A good routine is to run `followups` and `outreach` each morning.

---

## 6. Command reference

| Command | Purpose | Claude calls |
| --- | --- | --- |
| `init-db` | create or migrate the database | 0 |
| `ask --task T "prompt"` | send one test prompt | 1 (cached) |
| `usage` | calls, cache hits and tokens by task/model | 0 |
| `import-resume FILE.tex [--out] [--force]` | `.tex` to master YAML | 1, once ever |
| `validate-resume [PATH]` | check the master YAML | 0 |
| `add-job FILE [--url URL]` | parse a pasted posting; prints the slug | 1 |
| `show-job SLUG` | `runs/<slug>/job.md` | 0 |
| `find-orgs SLUG --site URL` | GitHub org candidates | 0 |
| `research SLUG --site URL --org O [--org O2] [--no-llm]` | `research.md` | 2 (0 with `--no-llm`) |
| `gaps SLUG [--no-llm]` | `gaps.md` | 1 (0 with `--no-llm`) |
| `docs SLUG [--compile] [--zip] [--contribution PR_URL]` | resume, cover letter, `changes.md` | 2 (+ up to 2 repairs) |
| `packet SLUG [--questions FILE]` | `packet.md`, renamed PDFs | 0 (1 with questions) |
| `open SLUG` | open the posting in your browser | 0 |
| `applied SLUG --channel C [--date D]` | record an application | 0 |
| `tracker [--status S] [--csv]` | list applications | 0 |
| `followups` | application follow-ups due | 0 |
| `contacts SLUG [--no-llm]` | `contacts.md` | 1 (0 with `--no-llm`) |
| `contacted ID --status S` | update a contact | 0 |
| `outreach` | networking follow-ups due | 0 |

Global option: `--config PATH` uses a config file other than `./config.yaml`.

A full run for one job is about 7-8 Claude calls. Check `cieea usage` now and then to see where
your tokens go.

---

## 7. Manual mode (no Claude Code, or your limit is reached)

Set `llm.mode: manual` in `config.yaml`. For each call CIEEA:

1. Writes `runs/_manual/prompt_NNN.md`.
2. Waits while you paste that prompt into any chat app.
3. Continues once you save the reply as `runs/_manual/answer_NNN.md` in the same folder.

Replies are validated and cached exactly as in normal mode.

---

## 8. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `claude -p` says not logged in | run `claude` once and sign in |
| Charges on an API account | unset `ANTHROPIC_API_KEY` in your shell profile |
| Usage limit reached | wait for the reset, or use manual mode |
| `unknown option` from claude | Claude Code changed a flag; run `claude --help` and update `cieea/llm.py` |
| Invalid JSON twice | the input is too large; trim the pasted text |
| GitHub 403 / 429 | set `GITHUB_TOKEN`; cached responses are not re-fetched |
| `research.md` has few website facts | the site is JavaScript-rendered or disallows crawling; paste text into `data/companies/<slug>/notes.txt` |
| `PolicyError` | you gave a LinkedIn/Facebook/Indeed/Glassdoor/Instagram URL; paste the text into a file instead |
| LaTeX `Missing $ inserted` | report it as a bug; every value should be escaped |
| Overleaf fails but local works | set the Overleaf compiler to pdfLaTeX |
| `no job artifact for slug` | check the slug that `add-job` printed |

---

## 9. Ground rules

- **Honesty.** Everything CIEEA writes about you comes from `master_resume.yaml`. Review
  `changes.md`, the cover letter and every draft answer before using them.
- **Platform rules.** You copy text from LinkedIn and similar sites by hand, and you submit and
  send everything yourself.
- **Open-source etiquette.** Read `CONTRIBUTING.md`, comment on an issue before starting, keep
  PRs small, and sign the CLA if one is required. One useful merged PR beats several trivial
  ones.
- **Privacy.** CIEEA stores only public GitHub profile fields and never collects emails. Keep
  `cieea.db`, `data/`, `runs/` and `.env` out of Git; `.gitignore` already does this.
