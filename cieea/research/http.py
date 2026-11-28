"""The only HTTP client: policy blocklist, robots.txt, per-host delay and a SQLite cache."""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

from cieea.config import Config, get_secret

log = logging.getLogger(__name__)

BLOCKED_DOMAINS = ("linkedin.com", "facebook.com", "indeed.com", "glassdoor.com", "instagram.com")
GITHUB_API_HOST = "api.github.com"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_LOW_REMAINING = 50
WEB_TTL_S = 7 * 24 * 3600
GITHUB_TTL_S = 24 * 3600
TIMEOUT_S = 20
_STORED_HEADERS = ("content-type", "etag", "last-modified")


class PolicyError(RuntimeError):
    """Raised for sites this tool must never fetch (paste their text instead)."""


@dataclass
class FetchResult:
    """A fetched (or cached) response."""

    url: str
    status: int
    text: str
    headers: dict[str, str] = field(default_factory=dict)
    from_cache: bool = False

    @property
    def content_type(self) -> str:
        """The lowercased Content-Type header, or ''."""
        return self.headers.get("content-type", "").lower()


def host_of(url: str) -> str:
    """Return the lowercased host of ``url`` ('' if none)."""
    return (urlsplit(url).hostname or "").lower()


def check_policy(url: str) -> None:
    """Raise PolicyError if ``url`` is on a blocked domain or one of its subdomains."""
    host = host_of(url)
    for domain in BLOCKED_DOMAINS:
        if host == domain or host.endswith("." + domain):
            raise PolicyError(
                f"{domain} is not fetched by policy. Copy the text you need into "
                f"data/companies/<company-slug>/(linkedin|facebook|notes).txt instead."
            )


class Fetcher:
    """Cached, robots-aware, rate-limited HTTP GET client.

    ``session``, ``sleep`` and ``clock`` are injectable for offline tests.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        cfg: Config,
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.conn = conn
        self.cfg = cfg
        self.user_agent = cfg.web.user_agent
        self.delay_s = cfg.web.delay_s
        self.session = session if session is not None else requests.Session()
        self.session.headers["User-Agent"] = self.user_agent
        self._sleep = sleep
        self._clock = clock
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser] = {}
        self.github_remaining: int | None = None

    # ---- public API --------------------------------------------------------

    @property
    def github_low(self) -> bool:
        """True when the GitHub rate limit is nearly used up; stop deep scans."""
        return self.github_remaining is not None and self.github_remaining < GITHUB_LOW_REMAINING

    def get(self, url: str, accept: str | None = None) -> FetchResult | None:
        """GET ``url`` through policy, cache and robots checks.

        Returns None (and logs) when robots.txt disallows the URL, the request
        fails, or the status is 400 or higher. Raises PolicyError for blocked sites.
        """
        check_policy(url)
        if not self.allowed(url):
            log.info("robots.txt disallows %s; skipping", url)
            return None
        result = self._request(url, accept)
        if result is None or result.status >= 400:
            log.info("GET %s failed (%s)", url, result.status if result else "error")
            return None
        return result

    def get_text(self, url: str, accept: str | None = None) -> str | None:
        """Return the response body as text, or None (see ``get``)."""
        result = self.get(url, accept)
        return result.text if result else None

    def get_json(self, url: str, accept: str | None = None) -> Any:
        """Return the parsed JSON body, or None if unavailable or not JSON."""
        text = self.get_text(url, accept)
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError:
            log.warning("GET %s: response is not JSON", url)
            return None

    def allowed(self, url: str) -> bool:
        """Return whether robots.txt allows our User-Agent to fetch ``url``."""
        host = host_of(url)
        if host == GITHUB_API_HOST:
            return True  # an API, not a crawlable site
        parser = self._robots.get(host)
        if parser is None:
            parser = self._load_robots(url)
            self._robots[host] = parser
        return parser.can_fetch(self.user_agent, url)

    # ---- internals ---------------------------------------------------------

    def _load_robots(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        parser = RobotFileParser(robots_url)
        result = self._request(robots_url, None)
        if result is not None and result.status in (401, 403):
            parser.disallow_all = True
        elif result is not None and 200 <= result.status < 300:
            parser.parse(result.text.splitlines())
        else:
            parser.allow_all = True
        return parser

    def _ttl(self, url: str) -> int:
        return GITHUB_TTL_S if host_of(url) == GITHUB_API_HOST else WEB_TTL_S

    def _now_iso(self) -> str:
        return dt.datetime.fromtimestamp(self._clock(), tz=dt.timezone.utc).isoformat()

    def _age_s(self, fetched_at: str) -> float:
        return self._clock() - dt.datetime.fromisoformat(fetched_at).timestamp()

    def _cached(self, row: sqlite3.Row, url: str) -> FetchResult:
        headers = json.loads(row["headers"] or "{}")
        return FetchResult(headers.pop("x-final-url", url), row["status"], row["body"] or "",
                           headers, from_cache=True)

    def _request(self, url: str, accept: str | None) -> FetchResult | None:
        row = self.conn.execute("SELECT * FROM http_cache WHERE url = ?", (url,)).fetchone()
        if row is not None and self._age_s(row["fetched_at"]) < self._ttl(url):
            return self._cached(row, url)

        headers = self._request_headers(url, accept)
        if row is not None:
            if row["etag"]:
                headers["If-None-Match"] = row["etag"]
            if row["last_modified"]:
                headers["If-Modified-Since"] = row["last_modified"]

        self._throttle(host_of(url))
        try:
            resp = self.session.get(url, headers=headers, timeout=TIMEOUT_S)
        except requests.RequestException as exc:
            log.warning("GET %s: %s", url, exc)
            return self._cached(row, url) if row is not None else None
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        if host_of(url) == GITHUB_API_HOST:
            self._track_rate_limit(resp_headers)

        if resp.status_code == 304 and row is not None:
            with self.conn:
                self.conn.execute("UPDATE http_cache SET fetched_at = ? WHERE url = ?",
                                  (self._now_iso(), url))
            return self._cached(row, url)
        final_url = getattr(resp, "url", None) or url
        if 200 <= resp.status_code < 300:
            self._store(url, final_url, resp.status_code, resp_headers, resp.text)
        kept = {k: resp_headers[k] for k in _STORED_HEADERS if k in resp_headers}
        return FetchResult(final_url, resp.status_code, resp.text, kept)

    def _request_headers(self, url: str, accept: str | None) -> dict[str, str]:
        headers: dict[str, str] = {"User-Agent": self.user_agent}
        if host_of(url) == GITHUB_API_HOST:
            headers["Accept"] = accept or "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = GITHUB_API_VERSION
            token = get_secret(self.cfg.github.token_env)
            if token:
                headers["Authorization"] = f"Bearer {token}"
        elif accept:
            headers["Accept"] = accept
        return headers

    def _store(self, url: str, final_url: str, status: int,
               headers: dict[str, str], body: str) -> None:
        kept = {k: headers[k] for k in _STORED_HEADERS if k in headers}
        if final_url != url:
            kept["x-final-url"] = final_url
        with self.conn:
            self.conn.execute(
                """INSERT OR REPLACE INTO http_cache
                   (url, status, etag, last_modified, headers, body, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (url, status, headers.get("etag"), headers.get("last-modified"),
                 json.dumps(kept), body, self._now_iso()),
            )

    def _throttle(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None:
            wait = self.delay_s - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = self._clock()

    def _track_rate_limit(self, headers: dict[str, str]) -> None:
        value = headers.get("x-ratelimit-remaining")
        if value is None or not value.strip().isdigit():
            return
        was_low = self.github_low
        self.github_remaining = int(value)
        if self.github_low and not was_low:
            log.warning("GitHub rate limit low: %d requests remaining; stopping deep scans",
                        self.github_remaining)
