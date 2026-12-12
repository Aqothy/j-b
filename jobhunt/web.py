"""Small HTTP and text helpers shared by the source adapters."""

import html
import re
import threading
import time
from datetime import UTC, datetime

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

TIMEOUT = 30
MAX_RATE_LIMIT_RETRIES = 2
MAX_RETRY_AFTER = 15.0

_local = threading.local()


class BlockedError(RuntimeError):
    """Raised when a target blocks automated requests behind an anti-bot challenge (e.g. Cloudflare)."""


def _session() -> requests.Session:
    """One Session per worker thread so cookies never race or leak across threads."""
    session = getattr(_local, "session", None)
    if session is None:
        session = requests.Session()
        session.headers["User-Agent"] = "jobhunt (personal job alerts)"
        # Retry transient 5xxs only; 429s are handled below so anti-bot challenges fail fast.
        retry = Retry(total=2, backoff_factor=2, status_forcelist=[500, 502, 503, 504], allowed_methods=None)
        session.mount("https://", HTTPAdapter(pool_maxsize=16, max_retries=retry))
        _local.session = session
    return session


def _request(method: str, url: str, **kwargs) -> requests.Response:
    session = _session()
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        response = session.request(method, url, timeout=TIMEOUT, **kwargs)
        if response.status_code in (403, 429) and "challenge" in response.headers.get("Cf-Mitigated", "").lower():
            raise BlockedError(f"Blocked by Cloudflare anti-bot challenge (HTTP {response.status_code}) on {url}")
        if response.status_code == 429 and attempt < MAX_RATE_LIMIT_RETRIES:
            try:
                delay = float(response.headers.get("Retry-After", ""))
            except ValueError:
                delay = 2.0 * (2**attempt)
            time.sleep(min(max(delay, 0.0), MAX_RETRY_AFTER))
            continue
        response.raise_for_status()
        return response
    raise AssertionError("unreachable")


def get_text(url: str, **params) -> str:
    return _request("GET", url, params=params).text


def get_json(url: str, **params):
    return _request("GET", url, params=params).json()


def post_json(url: str, body: dict):
    return _request("POST", url, json=body).json()


def html_to_text(markup: str) -> str:
    text = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", markup, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"[ \t\xa0]+", " ", text).strip()


def parse_time(value: str | int | float | None) -> datetime | None:
    """Parse an ISO string or a unix timestamp (seconds or milliseconds)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
