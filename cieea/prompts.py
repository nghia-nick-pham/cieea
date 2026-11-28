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

GAP_ACTION_RULES = (
    "reword = the candidate has it but the resume under-sells it or uses other words; "
    "add_project = no hands-on evidence and a small project would prove it; "
    "contribute_oss = best proven in one of the company's public repos; "
    "certification = the posting requires a cert, or a cloud/security/compliance area "
    "where certs screen candidates; "
    "learn = foundational gap, claiming it now would be dishonest. "
    "Copy each requirement text verbatim; priority 1 = most urgent, 3 = least"
)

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

SCREENING = """Draft answers to these job application screening questions.
Rules:
- Use ONLY facts from RESUME and PROFILE. Never invent employers, numbers,
  tools, dates, salary, visa status or personal details.
- If the material does not support an answer, say what the candidate should
  fill in, in square brackets.
- At most {max_words} words per answer, first person, plain and specific.
- Return one answer per question, in the same order, copying each question.
QUESTIONS: {questions}
PROFILE: {profile}
RESUME: {resume}"""

REPAIR = """{prompt}

YOUR PREVIOUS ANSWER:
{previous}

IT BROKE THESE RULES:
{violations}
Fix only these problems, keep everything else, and return the full JSON again."""

NOTES = """Write LinkedIn connection notes for a candidate applying to {title}
at {company}. One note per target, same order, each <= 280 characters, no
emojis, no flattery, no "hope this finds you well". Mention the role, one
specific shared point from the target's line, and a light ask (advice or a
short chat). Do not ask for a referral. Do not invent facts about the target.
CANDIDATE HIGHLIGHTS (true facts): {highlights}
TARGETS (category | who | why): {targets}
Return JSON {{"notes": ["..."]}}"""
