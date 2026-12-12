"""Markdown job tables hosted on GitHub (e.g. Canadian-Tech-Internships, SpeedyApply).

Config ident: `<owner>/<repo>/<branch>/<path>`, e.g. `negarprh/Canadian-Tech-Internships-2027/main/README.md`.
All configured tables are internship lists, so postings are marked `internship=True` and deduplicated
against direct ATS boards by normalized URL and ATS job key.
"""

import re
from datetime import UTC, datetime, timedelta

from jobhunt.identity import job_key, normalize_url
from jobhunt.models import Job, Source
from jobhunt.web import get_text, html_to_text

POLL_EVERY = timedelta(minutes=15)  # guarantees every 30-min cron tick runs without double-hitting on fallback

_HTML_HREF = re.compile(r'<a[^>]+href=["\'](https?://[^"\']+)["\']', re.I)
_MD_BADGE_LINK = re.compile(r"\[!\[[^\]]*\]\([^)]+\)\]\((https?://[^)\s]+)\)")
_MD_LINK = re.compile(r"(?<!!)\[[^\]]+\]\((https?://[^)\s]+)\)")
_MD_STRIP = re.compile(r"\[([^\]]+)\]\([^)]+\)|\*\*|\*|`|~~")
_SEPARATOR = re.compile(r"^[\s|:-]+$")
_CLOSED = re.compile(r"🔒|\bclosed\b", re.I)
_AGE_DAYS = re.compile(r"^(\d+)d$", re.I)

_COLUMN_ALIASES = {
    "company": "company",
    "role": "title",
    "position": "title",
    "title": "title",
    "location": "location",
    "locations": "location",
    "apply": "url",
    "posting": "url",
    "application": "url",
    "link": "url",
    "date posted": "date",
    "date": "date",
    "age": "date",
}


def fetch_jobs(source: Source) -> list[Job]:
    return parse_table(get_text(f"https://raw.githubusercontent.com/{source.ident}"))


def parse_table(markdown: str) -> list[Job]:
    jobs: dict[str, Job] = {}
    cols: dict[str, int] | None = None
    last_company = ""

    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            cols = None
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if _SEPARATOR.match(line):
            continue

        mapped = {
            _COLUMN_ALIASES[key]: i
            for i, cell in enumerate(cells)
            if (key := _clean_text(cell).lower()) in _COLUMN_ALIASES
        }
        if {"company", "title", "url"} <= set(mapped):
            cols = mapped
            last_company = ""
            continue
        if not cols or max(cols.values()) >= len(cells):
            continue

        apply_cell = cells[cols["url"]]
        if _CLOSED.search(apply_cell):
            continue
        raw_url = _extract_url(apply_cell)
        if not raw_url:
            continue

        company = _clean_text(cells[cols["company"]])
        if company in ("↳", '"', "''", ""):
            company = last_company
        else:
            last_company = company
        title = _clean_text(cells[cols["title"]])
        if not company or not title:
            continue

        location = _clean_text(cells[cols["location"]]) if "location" in cols else ""
        published_at = _parse_date(_clean_text(cells[cols["date"]])) if "date" in cols else None
        url = normalize_url(raw_url)
        key = job_key(url)
        jobs[key] = Job(
            key=key,
            url=url,
            company=company,
            title=title,
            location=location,
            published_at=published_at,
            internship=True,
        )
    return list(jobs.values())


def _extract_url(cell: str) -> str | None:
    for pattern in (_HTML_HREF, _MD_BADGE_LINK, _MD_LINK):
        if match := pattern.search(cell):
            return match.group(1)
    return None


def _clean_text(cell: str) -> str:
    text = html_to_text(cell) if "<" in cell else cell
    text = _MD_STRIP.sub(lambda m: m.group(1) or "", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    if match := _AGE_DAYS.match(value):
        return datetime.now(UTC) - timedelta(days=int(match.group(1)))
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None
