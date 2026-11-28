"""Load LinkedIn/Facebook/notes text the user pasted by hand (never scraped)."""

from __future__ import annotations

import re
from pathlib import Path

PREFERRED_FILES = ("linkedin.txt", "facebook.txt", "notes.txt")
MAX_CHARS = 8000
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def clean(text: str) -> str:
    """Collapse runs of spaces/tabs and blank lines; strip each line."""
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def load_pasted(company_slug: str, base: str | Path = Path("data/companies")) -> str:
    """Return the cleaned text of base/<slug>/*.txt, capped at 8,000 characters.

    linkedin.txt, facebook.txt and notes.txt come first, then any other .txt in
    name order. Returns '' when the directory does not exist.
    """
    if not _SLUG.match(company_slug):
        raise ValueError(f"invalid company slug: {company_slug!r}")
    folder = Path(base) / company_slug
    if not folder.is_dir():
        return ""
    files = [folder / name for name in PREFERRED_FILES if (folder / name).is_file()]
    files += sorted(p for p in folder.glob("*.txt") if p.name not in PREFERRED_FILES)
    sections = []
    for path in files:
        body = clean(path.read_text(encoding="utf-8", errors="replace"))
        if body:
            sections.append(f"## {path.name}\n{body}")
    return "\n\n".join(sections)[:MAX_CHARS]
