"""Greenhouse job boards. Config ident: the board token, e.g. `stripe` from boards.greenhouse.io/stripe."""

import html
import re

from jobhunt.identity import normalize_url
from jobhunt.models import Job, Source
from jobhunt.web import get_json, html_to_text, parse_time

API = "https://boards-api.greenhouse.io/v1/boards"
_VAGUE_LOCATION = re.compile(r"^(in[- ]?office|on[- ]?site|hybrid|remote|flexible|multiple locations?)$", re.I)


def fetch_jobs(source: Source) -> list[Job]:
    # The list endpoint omits descriptions; load_details() fetches them only for jobs that pass cheap filters.
    data = get_json(f"{API}/{source.ident}/jobs")
    return [
        Job(
            key=f"greenhouse:{job['id']}",
            url=normalize_url(job["absolute_url"]),
            company=source.name,
            title=job["title"].strip(),
            location=(job.get("location") or {}).get("name") or "",
            published_at=parse_time(job.get("first_published") or job.get("updated_at")),
            details_url=f"{API}/{source.ident}/jobs/{job['id']}",
        )
        for job in data["jobs"]
    ]


def load_details(job: Job) -> None:
    data = get_json(job.details_url)
    job.description = html_to_text(html.unescape(data.get("content", "")))  # content is escaped HTML
    # Some boards put "In-Office" or "Remote" in location and the actual cities in `offices`.
    if not job.location or _VAGUE_LOCATION.match(job.location.strip()):
        offices = [o.get("name", "").strip() for o in data.get("offices") or [] if o.get("name")]
        if offices:
            office_text = "; ".join(offices)
            job.location = f"{job.location} · {office_text}" if job.location else office_text
