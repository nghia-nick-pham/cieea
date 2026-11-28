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
