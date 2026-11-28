"""Prompt templates. Fill with str.format(); keep inputs small to save tokens."""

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
Format all start and end dates as YYYY-MM or lowercase "present".
Ids: exp1, exp2... for experience, proj1... for projects, edu1... for
education; bullet ids are <entry id>.b1, .b2 ... in order.
For each bullet list the skills/technologies it explicitly demonstrates.
RESUME:
<<<
{tex}
>>>"""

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
