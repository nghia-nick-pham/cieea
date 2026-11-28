"""Crawl a company website (same domain, prioritised paths) into cleaned Page records."""

from __future__ import annotations

import heapq
import logging
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from cieea.research import techdetect
from cieea.research.http import Fetcher
from cieea.schemas import Page

log = logging.getLogger(__name__)

PRIORITY_KEYWORDS = (
    "about", "product", "platform", "solutions", "customers", "careers", "jobs",
    "engineering", "blog", "tech", "developers", "docs", "open-source", "security",
)
STRIP_TAGS = ("script", "style", "nav", "footer", "header", "noscript", "svg")
MAX_PAGE_CHARS = 3000
SKIP_EXTENSIONS = (
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".zip", ".gz",
    ".css", ".js", ".json", ".xml", ".rss", ".mp4", ".mp3", ".woff", ".woff2", ".ttf",
)
GITHUB_RESERVED = {
    "about", "features", "pricing", "topics", "sponsors", "login", "join", "signup",
    "marketplace", "explore", "enterprise", "security", "site", "contact", "collections",
    "trending", "readme", "customer-stories", "team", "apps", "settings", "notifications",
}
_GITHUB_LINK = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})(?:/([A-Za-z0-9-]+))?",
    re.IGNORECASE,
)


def _site_key(host: str) -> str:
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def normalize_url(url: str) -> str:
    """Drop query and fragment, lowercase the host, and trim a trailing slash."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))


def priority(url: str) -> int:
    """Lower is crawled first: index of the first priority keyword in the path."""
    path = urlsplit(url).path.lower()
    for index, keyword in enumerate(PRIORITY_KEYWORDS):
        if keyword in path:
            return index
    return len(PRIORITY_KEYWORDS)


def github_org(href: str) -> str | None:
    """Return the GitHub org/user in a github.com link, or None."""
    match = _GITHUB_LINK.match(href.strip())
    if not match:
        return None
    first, second = match.group(1).lower(), (match.group(2) or "").lower()
    if first == "orgs":
        first = second
    if not first or first in GITHUB_RESERVED:
        return None
    return first


def _crawlable(url: str, site: str) -> bool:
    parts = urlsplit(url)
    return (parts.scheme in ("http", "https")
            and _site_key(parts.hostname or "") == site
            and not parts.path.lower().endswith(SKIP_EXTENSIONS))


def parse_page(url: str, html: str) -> tuple[Page, list[str]]:
    """Clean ``html`` into a Page and return it with the absolute links found on it."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else None
    links: list[str] = []
    orgs: list[str] = []
    for anchor in soup.find_all("a", href=True):
        href = urljoin(url, anchor["href"])
        org = github_org(href)
        if org and org not in orgs:
            orgs.append(org)
        links.append(href)
    for tag in soup.find_all(STRIP_TAGS):
        tag.decompose()
    root = soup.find("main") or soup.body or soup
    text = " ".join(root.get_text(" ").split())[:MAX_PAGE_CHARS]
    page = Page(url=url, title=title, text=text,
                techs=sorted(techdetect.detect(text)),
                github_links=[f"https://github.com/{o}" for o in orgs])
    return page, links


def crawl_company(fetcher: Fetcher, site: str, max_pages: int = 12) -> list[Page]:
    """Crawl ``site`` (same domain only) and return up to ``max_pages`` cleaned pages.

    Paths containing PRIORITY_KEYWORDS are visited first; robots.txt and the
    Fetcher cache apply to every request.
    """
    if "://" not in site:
        site = "https://" + site
    start = normalize_url(site)
    site_key = _site_key(urlsplit(start).hostname or "")
    frontier: list[tuple[int, int, str]] = [(-1, 0, start)]
    seen = {start}
    order = 1
    pages: list[Page] = []
    while frontier and len(pages) < max_pages:
        _, _, url = heapq.heappop(frontier)
        result = fetcher.get(url)
        if result is None:
            continue
        if result.content_type and "html" not in result.content_type:
            log.info("skipping non-HTML %s (%s)", url, result.content_type)
            continue
        page, links = parse_page(result.url or url, result.text)
        page.url = url
        pages.append(page)
        for link in links:
            candidate = normalize_url(link)
            if candidate in seen or not _crawlable(candidate, site_key):
                continue
            seen.add(candidate)
            heapq.heappush(frontier, (priority(candidate), order, candidate))
            order += 1
    return pages


def tech_evidence(pages: list[Page]) -> list[tuple[str, str]]:
    """Return (tech, url) evidence pairs across crawled pages."""
    return [(tech, page.url) for page in pages for tech in page.techs]
